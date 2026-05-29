from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.ai.codex_config import CodexAIConfigError
from webarchiver.ai.providers.claude import LLMProviderError, LLMProviderOutputError
from webarchiver.api.deps import db_session
from webarchiver.api.runtime import (
    generated_script_file_service,
    generated_script_run_service,
    generated_site_crawler_service,
    generated_script_workflow,
)

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
file_service = generated_script_file_service
run_service = generated_script_run_service
workflow = generated_script_workflow
site_crawler_service = generated_site_crawler_service


@router.post("")
def create_generated_script(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    raw_samples = payload.get("samples") or []
    if not isinstance(raw_samples, list):
        raise HTTPException(status_code=400, detail="samples must be a list")
    samples = _normalize_samples(raw_samples)
    trial_urls = _normalize_trial_urls(payload.get("trial_urls"))
    benchmark_cases = _normalize_benchmark_cases(payload.get("benchmark_cases"))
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
        "benchmark_cases": benchmark_cases,
        "summarize_samples": summarize_samples,
        "use_generated_spec": use_generated_spec,
    }
    if max_repair_attempts:
        workflow_kwargs["max_repair_attempts"] = max_repair_attempts
    if max_evaluation_repair_cycles:
        workflow_kwargs["max_evaluation_repair_cycles"] = max_evaluation_repair_cycles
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
        raise HTTPException(status_code=400, detail="automation_kind must be schedule")
    automation_kind = value.strip()
    if not automation_kind:
        return None
    if automation_kind != "schedule":
        raise HTTPException(status_code=400, detail="automation_kind must be schedule")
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


def _normalize_benchmark_cases(value: object) -> list[str | dict[str, object]] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail="benchmark_cases must be a list")
    normalized: list[str | dict[str, object]] = []
    for item in value:
        if isinstance(item, dict):
            raw_url = item.get("url")
            if not isinstance(raw_url, str):
                raise HTTPException(status_code=400, detail="benchmark_cases must contain string url values")
            url = raw_url.strip()
            if not url:
                continue
            normalized_item = dict(item)
            normalized_item["url"] = url
            normalized.append(normalized_item)
        else:
            if not isinstance(item, str):
                raise HTTPException(
                    status_code=400,
                    detail="benchmark_cases must contain strings or objects with string url",
                )
            url = item.strip()
            if url:
                normalized.append(url)
    if not normalized:
        raise HTTPException(status_code=400, detail="benchmark_cases must include at least one non-empty URL")
    return normalized
