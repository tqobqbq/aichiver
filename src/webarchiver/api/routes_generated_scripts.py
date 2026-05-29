from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.ai.codex_config import CodexAIConfigError
from webarchiver.ai.providers.claude import LLMProviderError, LLMProviderOutputError
from webarchiver.api.deps import db_session
from webarchiver.api.runtime import (
    generated_script_benchmark_dataset_service,
    generated_script_file_service,
    generated_script_run_service,
    generated_site_crawler_service,
    generated_script_workflow,
)

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
file_service = generated_script_file_service
run_service = generated_script_run_service
benchmark_dataset_service = generated_script_benchmark_dataset_service
workflow = generated_script_workflow
site_crawler_service = generated_site_crawler_service


@router.post("")
def create_generated_script(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    raw_samples = payload.get("samples") or []
    if not isinstance(raw_samples, list):
        raise HTTPException(status_code=400, detail="samples must be a list")
    samples = _normalize_samples(raw_samples)
    trial_urls = _normalize_trial_urls(payload.get("trial_urls"))
    benchmark_dataset_id = _optional_int(payload.get("benchmark_dataset_id"))
    summarize_samples = _optional_bool(payload.get("summarize_samples"), field_name="summarize_samples")
    use_generated_spec = _optional_bool(payload.get("use_generated_spec"), field_name="use_generated_spec")
    max_repair_attempts = _optional_non_negative_int(
        payload.get("max_repair_attempts"), field_name="max_repair_attempts"
    )
    max_evaluation_repair_cycles = _optional_non_negative_int(
        payload.get("max_evaluation_repair_cycles"), field_name="max_evaluation_repair_cycles"
    )
    workflow_kwargs: dict[str, object] = {
        "samples": samples,
        "suggested_script_name": str(payload.get("suggested_script_name") or "").strip() or None,
        "apex_domain": str(payload.get("apex_domain") or "").strip().lower() or None,
        "trial_urls": trial_urls,
        "benchmark_dataset_id": benchmark_dataset_id,
        "summarize_samples": summarize_samples,
        "use_generated_spec": use_generated_spec,
    }
    if max_repair_attempts:
        workflow_kwargs["max_repair_attempts"] = max_repair_attempts
    if max_evaluation_repair_cycles:
        workflow_kwargs["max_evaluation_repair_cycles"] = max_evaluation_repair_cycles
    provider_call_gate_fn = _generated_script_ai_budget_approval_gate_fn()
    if provider_call_gate_fn is not None:
        workflow_kwargs["provider_call_gate_fn"] = provider_call_gate_fn
    _enforce_generated_script_ai_token_quota(db)
    try:
        return workflow.create_and_optionally_trial(db, **workflow_kwargs)
    except LLMProviderOutputError as exc:
        detail: dict[str, object] = {"error": "ai_provider_invalid_output", "message": str(exc)}
        feedback = getattr(exc, "feedback", None)
        if isinstance(feedback, dict):
            detail["feedback"] = feedback
        raise HTTPException(
            status_code=502,
            detail=detail,
        ) from exc
    except CodexAIConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail={"error": "ai_provider_not_configured", "message": str(exc)},
        ) from exc
    except LLMProviderError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": "ai_provider_request_failed", "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/runs")
def list_generated_script_runs(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.list_generated_script_runs(db, limit=_bounded_limit(limit))


@router.get("/automation-requests")
def list_generated_crawler_automation_requests(
    limit: int = 20,
    status: str | None = None,
    automation_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.list_generated_crawler_automation_requests(
        db,
        limit=_bounded_limit(limit),
        status=status,
        automation_kind=_optional_automation_kind(automation_kind),
    )


@router.post("/automation-requests")
def record_generated_crawler_automation_requests(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.record_generated_crawler_automation_requests(db, limit=_bounded_limit(limit))


@router.post("/automation-requests/reclaim-stale")
def reclaim_stale_generated_crawler_automation_requests(
    limit: int = 20,
    max_stalled_count: int = 3,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return run_service.reclaim_stale_generated_crawler_automation_requests(
        db,
        limit=_bounded_limit(limit),
        max_stalled_count=_max_stalled_count(max_stalled_count),
    )


@router.post("/automation-requests/retry-requeue-ready")
def retry_requeue_ready_generated_crawler_automation_requests(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    automation_kind = _optional_automation_kind(payload.get("automation_kind"))
    try:
        return run_service.retry_requeue_ready_generated_crawler_automation_requests(
            db,
            reviewer=reviewer,
            limit=_bounded_limit(_optional_int_value(payload.get("limit"), default=20, field_name="limit")),
            automation_kind=automation_kind,
            max_retry_count=payload.get("max_retry_count", 3),
            initial_backoff_seconds=payload.get("initial_backoff_seconds", 300),
            max_backoff_seconds=payload.get("max_backoff_seconds", 3600),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/dead-letter-requeue")
def requeue_dead_letter_generated_crawler_automation_requests(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    automation_kind = _optional_automation_kind(payload.get("automation_kind"))
    try:
        return run_service.requeue_dead_letter_generated_crawler_automation_requests(
            db,
            reviewer=reviewer,
            limit=_bounded_limit(_optional_int_value(payload.get("limit"), default=20, field_name="limit")),
            automation_kind=automation_kind,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/claim-next")
def claim_next_generated_crawler_automation_request(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    automation_kind = _optional_automation_kind(payload.get("automation_kind"))
    automation_status = _optional_text_token(payload.get("automation_status"), field_name="automation_status", max_length=120)
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.claim_next_generated_crawler_automation_request(
            db,
            worker_id=worker_id,
            automation_kind=automation_kind,
            automation_status=automation_status,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/requeue")
def requeue_failed_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    try:
        return run_service.requeue_failed_generated_crawler_automation_request(
            db,
            request_id=request_id,
            reviewer=reviewer,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/retry-requeue")
def retry_requeue_failed_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    try:
        return run_service.retry_requeue_failed_generated_crawler_automation_request(
            db,
            request_id=request_id,
            reviewer=reviewer,
            max_retry_count=payload.get("max_retry_count", 3),
            initial_backoff_seconds=payload.get("initial_backoff_seconds", 300),
            max_backoff_seconds=payload.get("max_backoff_seconds", 3600),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/claim")
def claim_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.claim_generated_crawler_automation_request(
            db,
            request_id=request_id,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/heartbeat")
def heartbeat_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    worker_stage = _required_text(payload.get("worker_stage"), field_name="worker_stage")
    progress_summary = _optional_limited_object(payload.get("progress_summary"), field_name="progress_summary")
    try:
        return run_service.heartbeat_generated_crawler_automation_request(
            db,
            request_id=request_id,
            worker_id=worker_id,
            claim_token=claim_token,
            worker_stage=worker_stage,
            progress_summary=progress_summary,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/renew")
def renew_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return run_service.renew_generated_crawler_automation_request(
            db,
            request_id=request_id,
            worker_id=worker_id,
            claim_token=claim_token,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/automation-requests/{request_id}/complete")
def complete_generated_crawler_automation_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    claim_token = _required_text(payload.get("claim_token"), field_name="claim_token")
    completion_status = _completion_status(payload.get("completion_status"))
    completion_summary = _optional_summary(payload.get("completion_summary"))
    try:
        return run_service.complete_generated_crawler_automation_request(
            db,
            request_id=request_id,
            worker_id=worker_id,
            claim_token=claim_token,
            completion_status=completion_status,
            completion_summary=completion_summary,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers")
def create_generated_site_crawler(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.create_site_crawler(
            db,
            crawler_key=payload.get("crawler_key"),
            script_id=payload.get("script_id"),
            apex_domain_id=payload.get("apex_domain_id"),
            latest_run_id=payload.get("latest_run_id"),
            route_package_id=payload.get("route_package_id"),
            site_name=payload.get("site_name"),
            owner=payload.get("owner"),
            status=str(payload.get("status") or "draft"),
            deployment_status=str(payload.get("deployment_status") or "not_deployed"),
            schedule_status=str(payload.get("schedule_status") or "inactive"),
            review_status=str(payload.get("review_status") or "unreviewed"),
            scope=payload.get("scope"),
            seed_urls=payload.get("seed_urls"),
            topic_objective=payload.get("topic_objective"),
            schedule=payload.get("schedule"),
            field_schema=payload.get("field_schema"),
            quality_slo=payload.get("quality_slo"),
            storage_policy=payload.get("storage_policy"),
            metadata=payload.get("metadata"),
            next_due_at=_optional_datetime(payload.get("next_due_at")),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers")
def list_generated_site_crawlers(
    limit: int = 20,
    status: str | None = None,
    schedule_status: str | None = None,
    review_status: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.list_site_crawlers(
            db,
            limit=_bounded_limit(limit),
            status=status,
            schedule_status=schedule_status,
            review_status=review_status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/schedule-requests")
def record_due_generated_site_crawler_schedule_requests(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_due_schedule_requests(db, limit=_bounded_limit(limit))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/schedule-worker-tick")
def tick_generated_site_crawler_schedule_worker(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    worker_id = _required_text(payload.get("worker_id"), field_name="worker_id")
    visibility_timeout_seconds = _visibility_timeout_seconds(payload.get("visibility_timeout_seconds"))
    try:
        return site_crawler_service.schedule_worker_tick(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/schedule-requests/{request_id}/advance-cursor")
def advance_generated_site_crawler_schedule_cursor(
    request_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    payload = payload or {}
    try:
        return site_crawler_service.advance_schedule_cursor_from_request(
            db,
            request_id=request_id,
            now=_optional_datetime_field(payload.get("advanced_at"), field_name="advanced_at"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/payloads")
def record_generated_site_crawler_useful_payload(
    crawler_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        payload_bytes, content_type = _useful_payload_bytes_and_content_type(payload)
        return site_crawler_service.record_useful_payload(
            db,
            crawler_id=crawler_id,
            generated_run_id=_required_positive_int(payload.get("generated_run_id"), field_name="generated_run_id"),
            payload=payload_bytes,
            content_type=content_type,
            idempotency_key=_optional_text_token(payload.get("idempotency_key"), field_name="idempotency_key"),
            source_capture_kind=_optional_text_token(
                payload.get("source_capture_kind"),
                field_name="source_capture_kind",
                max_length=16,
            ),
            source_capture_id=_optional_positive_int(
                payload.get("source_capture_id"),
                field_name="source_capture_id",
            ),
            template_noise_ratio=_optional_ratio(payload.get("template_noise_ratio"), field_name="template_noise_ratio"),
            source_response_digest=_optional_text_token(
                payload.get("source_response_digest"),
                field_name="source_response_digest",
                max_length=71,
            ),
            schema_version=_optional_text_token(payload.get("schema_version"), field_name="schema_version", max_length=64),
            selector_version=_optional_text_token(
                payload.get("selector_version"),
                field_name="selector_version",
                max_length=64,
            ),
            provenance=_optional_limited_object(payload.get("provenance"), field_name="provenance"),
            storage_skip_decision=_optional_bool(
                payload.get("storage_skip_decision"),
                field_name="storage_skip_decision",
            ),
            storage_skip_reason=_optional_text_token(
                payload.get("storage_skip_reason"),
                field_name="storage_skip_reason",
                max_length=120,
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-drift-repair-requests")
def enqueue_generated_site_crawler_selector_drift_repair_requests(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.enqueue_selector_drift_repair_requests(
            db,
            site_crawler_id=crawler_id,
            limit=_bounded_limit(int(body.get("limit", 20))),
            generated_run_id=body.get("generated_run_id"),
            min_payload_count=int(body.get("min_payload_count", 3)),
            field_missing_rate_threshold=float(body.get("field_missing_rate_threshold", 0.5)),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-drift-repair-requests/{request_id}/process-claimed")
def process_claimed_generated_site_crawler_selector_drift_repair_request(
    request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.process_claimed_selector_drift_repair_request(
            db,
            request_id=request_id,
            worker_id=_required_text(payload.get("worker_id"), field_name="worker_id"),
            claim_token=_required_text(payload.get("claim_token"), field_name="claim_token"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-drift-repair-requests/{request_id}/candidate-selector-trials")
def record_generated_site_crawler_selector_drift_candidate_selector_trials(
    request_id: int,
    limit: int = 20,
    max_source_bytes: int = 262_144,
    max_candidate_selectors: int = 8,
    min_candidate_success_rate: float = 0.8,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_selector_drift_candidate_selector_trials(
            db,
            request_id=request_id,
            limit=_bounded_limit(limit),
            max_source_bytes=max_source_bytes,
            max_candidate_selectors=max_candidate_selectors,
            min_candidate_success_rate=min_candidate_success_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-repair-trials/{trial_id}/approval")
def approve_generated_site_crawler_selector_repair_trial(
    trial_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.approve_selector_drift_candidate_selector_trial(
            db,
            trial_id=trial_id,
            decision=_required_text(payload.get("decision"), field_name="decision"),
            reviewer_id=_required_text(payload.get("reviewer_id"), field_name="reviewer_id", max_length=255),
            review_note=_optional_text_token(payload.get("review_note"), field_name="review_note", max_length=1000),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-repair-approvals/{approval_id}/update-proposal")
def record_generated_site_crawler_selector_update_proposal(
    approval_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_selector_drift_selector_update_proposal(
            db,
            approval_id=approval_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-update-proposals/{proposal_id}/materialization-requests")
def record_generated_site_crawler_selector_materialization_request(
    proposal_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.record_selector_drift_selector_materialization_request(
            db,
            proposal_id=proposal_id,
            materialization_kind=str(body.get("materialization_kind") or "generated_spec_selector_materialization"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-materialization-requests/{materialization_request_id}/process")
def process_generated_site_crawler_selector_materialization_request(
    materialization_request_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.process_selector_drift_selector_materialization_request(
            db,
            materialization_request_id=materialization_request_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-materialization-requests/{materialization_request_id}/materialize-deterministic-patch-artifact")
def materialize_generated_site_crawler_selector_deterministic_patch_artifact(
    materialization_request_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.materialize_selector_drift_deterministic_patch_artifact(
            db,
            materialization_request_id=materialization_request_id,
            limit=int(body.get("limit") or 20),
            max_source_bytes=int(body.get("max_source_bytes") or 262_144),
            max_candidate_selectors=int(body.get("max_candidate_selectors") or 8),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-materialization-requests/{materialization_request_id}/patch-artifacts")
def record_generated_site_crawler_selector_patch_artifact(
    materialization_request_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.record_selector_drift_selector_patch_artifact(
            db,
            materialization_request_id=materialization_request_id,
            patch_storage_key=_required_text(payload.get("patch_storage_key"), field_name="patch_storage_key", max_length=1024),
            patch_digest=_required_text(payload.get("patch_digest"), field_name="patch_digest", max_length=160),
            patch_size_bytes=_required_positive_int(payload.get("patch_size_bytes"), field_name="patch_size_bytes"),
            patch_content_type=_required_text(
                payload.get("patch_content_type") or "application/json",
                field_name="patch_content_type",
                max_length=120,
            ),
            patch_schema_version=_required_text(
                payload.get("patch_schema_version") or "generated-site-crawler-selector-patch-v1",
                field_name="patch_schema_version",
                max_length=96,
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/verify")
def verify_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.verify_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            max_patch_bytes=int(body.get("max_patch_bytes") or 65_536),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/apply")
def apply_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.apply_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            max_patch_bytes=int(body.get("max_patch_bytes") or 65_536),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-trial")
def post_apply_trial_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.post_apply_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            max_patch_bytes=int(body.get("max_patch_bytes") or 65_536),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-source-trial")
def post_apply_source_trial_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.post_apply_source_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            limit=int(body.get("limit") or 20),
            max_source_bytes=int(body.get("max_source_bytes") or 262_144),
            max_patch_bytes=int(body.get("max_patch_bytes") or 65_536),
            min_success_rate=float(body.get("min_success_rate") or 0.8),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-live-payload-trial")
def post_apply_live_payload_trial_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.post_apply_live_payload_trial_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            limit=int(body.get("limit") or 20),
            max_source_bytes=int(body.get("max_source_bytes") or 262_144),
            max_text_chars=int(body.get("max_text_chars") or 65_536),
            min_field_coverage_ratio=float(body.get("min_field_coverage_ratio") or 0.8),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/promotion-review")
def review_generated_site_crawler_selector_patch_artifact_promotion(
    patch_artifact_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.review_selector_drift_selector_patch_promotion(
            db,
            patch_artifact_id=patch_artifact_id,
            decision=_required_text(payload.get("decision"), field_name="decision", max_length=32),
            reviewer_id=_required_text(payload.get("reviewer_id"), field_name="reviewer_id", max_length=255),
            review_note=_optional_text_token(payload.get("review_note"), field_name="review_note", max_length=1000),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/rollback")
def rollback_generated_site_crawler_selector_patch_artifact(
    patch_artifact_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.rollback_selector_drift_selector_patch_artifact(
            db,
            patch_artifact_id=patch_artifact_id,
            reviewer_id=_required_text(payload.get("reviewer_id"), field_name="reviewer_id", max_length=255),
            rollback_reason=_optional_text_token(
                payload.get("rollback_reason"),
                field_name="rollback_reason",
                max_length=1000,
            ),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-health-rollback-controller")
def run_generated_site_crawler_selector_patch_health_rollback_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_health_rollback_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            limit=int(body.get("limit") or 20),
            min_payload_count=int(body.get("min_payload_count") or 3),
            generated_run_id=body.get("generated_run_id"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-auto-promotion-controller")
def run_generated_site_crawler_selector_patch_auto_promotion_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_auto_promotion_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            limit=int(body.get("limit") or 20),
            min_holdout_payload_count=int(body.get("min_holdout_payload_count") or 10),
            max_rejected_payload_rate=float(body.get("max_rejected_payload_rate") or 0.2),
            generated_run_id=body.get("generated_run_id"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-registry-promotion-controller")
def run_generated_site_crawler_selector_patch_registry_promotion_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_registry_promotion_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-script-registry-activation-controller")
def run_generated_site_crawler_selector_patch_script_registry_activation_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_script_registry_activation_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-deployment-rollout-controller")
def run_generated_site_crawler_selector_patch_deployment_rollout_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_deployment_rollout_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-schedule-activation-controller")
def run_generated_site_crawler_selector_patch_schedule_activation_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_schedule_activation_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/selector-patch-schedule-request-enqueue-controller")
def run_generated_site_crawler_selector_patch_schedule_request_enqueue_controller(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    try:
        return site_crawler_service.selector_patch_schedule_request_enqueue_controller(
            db,
            crawler_id=crawler_id,
            apply=_optional_bool(body.get("apply"), field_name="apply"),
            patch_artifact_id=body.get("patch_artifact_id"),
            limit=int(body.get("limit") or 20),
            now=_optional_datetime_field(body.get("now"), field_name="now"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/site-crawlers/{crawler_id}")
def get_generated_site_crawler(crawler_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    row = site_crawler_service.get_site_crawler(db, crawler_id)
    if row is None:
        raise HTTPException(status_code=404, detail="generated site crawler not found")
    return row


@router.post("/site-crawlers/{crawler_id}/review")
def review_generated_site_crawler(
    crawler_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    reviewer = _required_text(payload.get("reviewer"), field_name="reviewer")
    review_status = _required_text(payload.get("review_status"), field_name="review_status")
    try:
        return site_crawler_service.review_site_crawler(
            db,
            crawler_id=crawler_id,
            review_status=review_status,
            reviewer=reviewer,
            review_note=_optional_review_note(payload.get("review_note")),
            status=_optional_status(payload.get("status")),
            schedule_status=_optional_schedule_status(payload.get("schedule_status")),
            deployment_status=_optional_deployment_status(payload.get("deployment_status")),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/runs/{run_id}")
def get_generated_script_run(run_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    run = run_service.get_generated_script_run(db, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="generated script run not found")
    return run


@router.get("")
def list_generated_scripts() -> dict[str, list[str]]:
    return file_service.list_generated_scripts()


@router.get("/{script_name}/preview")
def preview_generated_script(script_name: str) -> dict[str, object]:
    try:
        return file_service.preview_generated_script(script_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="generated script not found") from exc


@router.get("/{script_name}/diff/{other_script_name}")
def diff_generated_scripts(script_name: str, other_script_name: str) -> dict[str, object]:
    try:
        return file_service.diff_generated_scripts(script_name, other_script_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="one or both generated scripts not found") from exc


def _optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="benchmark_dataset_id must be an integer") from exc
    if result < 1:
        raise HTTPException(status_code=400, detail="benchmark_dataset_id must be a positive integer")
    return result


def _required_positive_int(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a positive integer")
    if value < 1:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a positive integer")
    return value


def _optional_positive_int(value: object, *, field_name: str) -> int | None:
    if value in (None, ""):
        return None
    return _required_positive_int(value, field_name=field_name)


def _optional_non_negative_float(value: object, *, field_name: str) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a non-negative number")
    parsed = float(value)
    if parsed < 0:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a non-negative number")
    return parsed


def _required_non_negative_float(value: object, *, field_name: str) -> float:
    parsed = _optional_non_negative_float(value, field_name=field_name)
    if parsed is None:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    return parsed


def _optional_text_value(value: object, *, default: str | None) -> str | None:
    if value in (None, ""):
        return default
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="value must be a string")
    text = value.strip()
    return text or default


def _optional_query_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _enforce_generated_script_ai_token_quota(db: Session) -> None:
    if os.getenv("WEBARCHIVER_AI_TOKEN_QUOTA_ENFORCEMENT_ENABLED", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return
    max_tokens = _optional_env_positive_int("WEBARCHIVER_AI_TOKEN_QUOTA_MAX_TOKENS")
    if max_tokens is None:
        return
    window_seconds = _optional_env_positive_int("WEBARCHIVER_AI_TOKEN_QUOTA_WINDOW_SECONDS") or 3600
    requested_tokens = _optional_env_non_negative_int("WEBARCHIVER_AI_TOKEN_QUOTA_REQUEST_ESTIMATE_TOKENS") or 0
    quota_profile = run_service.enforce_ai_call_token_quota(
        db,
        max_tokens=max_tokens,
        window_seconds=window_seconds,
        requested_tokens=requested_tokens,
    )
    if quota_profile.get("decision") == "blocked":
        raise HTTPException(status_code=429, detail=quota_profile)


def _generated_script_ai_budget_approval_gate_fn():
    if os.getenv("WEBARCHIVER_AI_BUDGET_APPROVAL_ENFORCEMENT_ENABLED", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return None

    def _gate(db: Session, provider_stage: str) -> None:
        _enforce_generated_script_ai_budget_approval(db, provider_stage=provider_stage)

    return _gate


def _enforce_generated_script_ai_budget_approval(db: Session, *, provider_stage: str | None = None) -> None:
    budget_scope = os.getenv("WEBARCHIVER_AI_BUDGET_APPROVAL_SCOPE", "generatedscripts").strip()
    if not budget_scope:
        raise HTTPException(status_code=503, detail="WEBARCHIVER_AI_BUDGET_APPROVAL_SCOPE is required")
    requested_tokens = _optional_env_non_negative_int("WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_TOKENS")
    if requested_tokens is None:
        requested_tokens = _optional_env_non_negative_int("WEBARCHIVER_AI_TOKEN_QUOTA_REQUEST_ESTIMATE_TOKENS") or 0
    requested_cost = _optional_env_non_negative_float("WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_COST") or 0.0
    lookback_seconds = _optional_env_positive_int("WEBARCHIVER_AI_BUDGET_APPROVAL_LOOKBACK_SECONDS") or 3600
    approval_limit = _optional_env_positive_int("WEBARCHIVER_AI_BUDGET_APPROVAL_LIMIT") or 1000
    provider = _optional_env_text("WEBARCHIVER_AI_BUDGET_APPROVAL_PROVIDER")
    model = _optional_env_text("WEBARCHIVER_AI_BUDGET_APPROVAL_MODEL")
    approval_profile = run_service.enforce_ai_budget_approval(
        db,
        budget_scope=budget_scope,
        requested_tokens=requested_tokens,
        requested_cost=requested_cost,
        provider=provider,
        model=model,
        provider_stage=provider_stage,
        lookback_seconds=lookback_seconds,
        approval_limit=approval_limit,
    )
    if approval_profile.get("decision") == "blocked":
        raise HTTPException(status_code=429, detail=approval_profile)


def _optional_env_positive_int(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=f"{name} must be a positive integer") from exc
    if parsed < 1:
        raise HTTPException(status_code=503, detail=f"{name} must be a positive integer")
    return parsed


def _optional_env_non_negative_int(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=f"{name} must be a non-negative integer") from exc
    if parsed < 0:
        raise HTTPException(status_code=503, detail=f"{name} must be a non-negative integer")
    return parsed


def _optional_env_non_negative_float(name: str) -> float | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    try:
        parsed = float(value)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=f"{name} must be a non-negative number") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise HTTPException(status_code=503, detail=f"{name} must be a non-negative number")
    return parsed


def _optional_env_text(name: str) -> str | None:
    value = os.getenv(name)
    if value is None:
        return None
    text = value.strip()
    return text or None


def _optional_datetime(value: object) -> datetime | None:
    return _optional_datetime_field(value, field_name="next_due_at")


def _optional_datetime_field(value: object, *, field_name: str) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field_name} must be an ISO 8601 datetime string")
    text = value.strip()
    if not text:
        return None
    try:
        normalized = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{field_name} must be an ISO 8601 datetime string") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _required_datetime_field(value: object, *, field_name: str) -> datetime:
    parsed = _optional_datetime_field(value, field_name=field_name)
    if parsed is None:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    return parsed


def _bounded_limit(value: int) -> int:
    if value < 1 or value > 100:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 100")
    return value


def _optional_int_value(value: object, *, default: int, field_name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"{field_name} must be an integer")
    return value


def _optional_non_negative_int_value(value: object, *, default: int, field_name: str) -> int:
    parsed = _optional_int_value(value, default=default, field_name=field_name)
    if parsed < 0:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a non-negative integer")
    return parsed


def _required_text(value: object, *, field_name: str, max_length: int = 120) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    text = value.strip()
    if not text:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    if len(text) > max_length:
        raise HTTPException(status_code=400, detail=f"{field_name} must be {max_length} characters or fewer")
    return text


def _optional_text_token(value: object, *, field_name: str, max_length: int = 255) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name=field_name, max_length=max_length)


def _optional_dict(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="summary fields must be objects")
    return value


def _optional_ratio(value: object, *, field_name: str) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a number between 0 and 1")
    ratio = float(value)
    if ratio < 0 or ratio > 1:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a number between 0 and 1")
    return ratio


def _ratio_value(value: object, *, field_name: str) -> float:
    ratio = _optional_ratio(value, field_name=field_name)
    if ratio is None:
        raise HTTPException(status_code=400, detail=f"{field_name} must be a number between 0 and 1")
    return ratio


def _useful_payload_bytes_and_content_type(payload: dict[str, object]) -> tuple[bytes, str]:
    if "payload" not in payload:
        raise HTTPException(status_code=400, detail="payload is required")
    raw_payload = payload.get("payload")
    content_type = _optional_text_token(payload.get("content_type"), field_name="content_type", max_length=120)
    if isinstance(raw_payload, bytes):
        data = raw_payload
        default_content_type = "application/octet-stream"
    elif isinstance(raw_payload, bytearray):
        data = bytes(raw_payload)
        default_content_type = "application/octet-stream"
    elif isinstance(raw_payload, str):
        data = raw_payload.encode("utf-8")
        default_content_type = "text/plain; charset=utf-8"
    elif isinstance(raw_payload, (dict, list)):
        data = json.dumps(raw_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        default_content_type = "application/json"
    else:
        raise HTTPException(status_code=400, detail="payload must be a string, object, array, or bytes")
    if not data:
        raise HTTPException(status_code=400, detail="payload must not be empty")
    return data, content_type or default_content_type


def _optional_automation_kind(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="automation_kind must be schedule, sensor, or repair")
    automation_kind = value.strip()
    if not automation_kind:
        return None
    if automation_kind not in {"schedule", "sensor", "repair"}:
        raise HTTPException(status_code=400, detail="automation_kind must be schedule, sensor, or repair")
    return automation_kind


def _optional_repair_action(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=_REPAIR_ACTION_ERROR)
    repair_action = value.strip()
    if not repair_action:
        return None
    if repair_action not in {
        "manual_review_before_requeue",
        "prioritize_generated_spec_or_schema_repair",
        "inspect_worker_runtime",
        "inspect_failed_request_summary",
    }:
        raise HTTPException(status_code=400, detail=_REPAIR_ACTION_ERROR)
    return repair_action


def _optional_failure_reason(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="failure_reason must be a compact low-cardinality token")
    failure_reason = value.strip()
    if not failure_reason:
        return None
    if len(failure_reason) > 160:
        raise HTTPException(status_code=400, detail="failure_reason must be a compact low-cardinality token")
    if any(marker in failure_reason.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        raise HTTPException(status_code=400, detail="failure_reason must be a compact low-cardinality token")
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in failure_reason):
        raise HTTPException(status_code=400, detail="failure_reason must be a compact low-cardinality token")
    return failure_reason


_REPAIR_ACTION_ERROR = (
    "repair_action must be manual_review_before_requeue, "
    "prioritize_generated_spec_or_schema_repair, inspect_worker_runtime, "
    "or inspect_failed_request_summary"
)


def _visibility_timeout_seconds(value: object) -> int:
    if value is None:
        return 300
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail="visibility_timeout_seconds must be an integer")
    if value < 1 or value > 3600:
        raise HTTPException(status_code=400, detail="visibility_timeout_seconds must be between 1 and 3600")
    return value


def _max_stalled_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail="max_stalled_count must be an integer")
    if value < 1 or value > 100:
        raise HTTPException(status_code=400, detail="max_stalled_count must be between 1 and 100")
    return value


def _completion_status(value: object) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="completion_status must be completed or failed")
    status = value.strip()
    if status not in {"completed", "failed"}:
        raise HTTPException(status_code=400, detail="completion_status must be completed or failed")
    return status


def _optional_summary(value: object) -> dict[str, object] | None:
    return _optional_limited_object(value, field_name="completion_summary")


def _optional_limited_object(value: object, *, field_name: str) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail=f"{field_name} must be an object")
    if len(value) > 20:
        raise HTTPException(status_code=400, detail=f"{field_name} must contain 20 fields or fewer")
    return value


def _optional_review_note(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name="review_note", max_length=2000)


def _optional_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name="status")


def _optional_schedule_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name="schedule_status")


def _optional_deployment_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name="deployment_status")


def _optional_bool(value: object, *, field_name: str) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise HTTPException(status_code=400, detail=f"{field_name} must be a boolean")


def _optional_non_negative_int(value: object, *, field_name: str) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a non-negative integer")
    if value < 0:
        raise HTTPException(status_code=400, detail=f"{field_name} must be >= 0")
    if value > 5:
        raise HTTPException(status_code=400, detail=f"{field_name} must be <= 5 to bound LLM cost")
    return value


def _normalize_samples(samples: list[object]) -> list[dict[str, object]]:
    if not samples:
        raise HTTPException(status_code=400, detail="samples must include at least one sample")
    normalized: list[dict[str, object]] = []
    for sample in samples:
        if not isinstance(sample, dict):
            raise HTTPException(status_code=400, detail="samples must contain objects")
        raw_url = sample.get("url")
        if raw_url is None:
            raise HTTPException(status_code=400, detail="samples must include non-empty url values")
        if not isinstance(raw_url, str):
            raise HTTPException(status_code=400, detail="samples must include string url values")
        url = raw_url.strip()
        if not url:
            raise HTTPException(status_code=400, detail="samples must include non-empty url values")
        normalized_sample = dict(sample)
        normalized_sample["url"] = url
        normalized.append(normalized_sample)
    return normalized


def _normalize_trial_urls(value: object) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail="trial_urls must be a list")
    if not value:
        return None
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise HTTPException(status_code=400, detail="trial_urls must contain strings")
        url = item.strip()
        if not url:
            raise HTTPException(status_code=400, detail="trial_urls must include non-empty URL values")
        normalized.append(url)
    return normalized


def _normalize_benchmark_urls(urls: list[object]) -> list[str | dict[str, object]]:
    normalized: list[str | dict[str, object]] = []
    for item in urls:
        if isinstance(item, dict):
            raw_url = item.get("url")
            if not isinstance(raw_url, str):
                raise HTTPException(status_code=400, detail="urls must contain string url values")
            url = raw_url.strip()
            if not url:
                continue
            normalized_item = dict(item)
            normalized_item["url"] = url
            normalized.append(normalized_item)
        else:
            if not isinstance(item, str):
                raise HTTPException(status_code=400, detail="urls must contain strings or objects with string url")
            url = item.strip()
            if url:
                normalized.append(url)
    if not normalized:
        raise HTTPException(status_code=400, detail="urls must include at least one non-empty URL")
    return normalized
