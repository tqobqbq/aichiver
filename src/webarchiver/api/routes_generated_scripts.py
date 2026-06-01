from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.site_ai.codex_config import CodexAIConfigError
from webarchiver.site_ai.providers.claude import LLMProviderError, LLMProviderOutputError
from webarchiver.api.deps import db_session
from webarchiver.api.runtime import (
    generated_script_file_service,
    generated_script_workflow,
)

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
file_service = generated_script_file_service
workflow = generated_script_workflow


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
