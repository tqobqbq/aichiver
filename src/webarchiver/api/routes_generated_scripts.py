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


@router.get("/site-crawlers/due")
def list_due_generated_site_crawlers(
    limit: int = 20,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return site_crawler_service.list_due_schedule_crawlers(db, limit=_bounded_limit(limit))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/schedule-worker-tick")
def tick_generated_site_crawler_schedule_worker(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        body = payload if isinstance(payload, dict) else {}
        return site_crawler_service.schedule_worker_tick(db, now=_optional_datetime_field(body.get("now"), field_name="now"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/site-crawlers/{crawler_id}/advance-schedule-cursor")
def advance_generated_site_crawler_schedule_cursor(
    crawler_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    payload = payload or {}
    try:
        return site_crawler_service.advance_schedule_cursor(
            db,
            crawler_id=crawler_id,
            completion_status=_completion_status(payload.get("completion_status")),
            completed_at=_optional_datetime_field(payload.get("completed_at"), field_name="completed_at"),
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


def _bounded_limit(value: int) -> int:
    if value < 1 or value > 100:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 100")
    return value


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


def _optional_ratio(value: object, *, field_name: str) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a number between 0 and 1")
    ratio = float(value)
    if ratio < 0 or ratio > 1:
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


def _completion_status(value: object) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="completion_status must be completed or failed")
    status = value.strip()
    if status not in {"completed", "failed"}:
        raise HTTPException(status_code=400, detail="completion_status must be completed or failed")
    return status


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
