from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.ai.codex_config import CodexAIConfigError
from webarchiver.ai.providers.claude import LLMProviderError, LLMProviderOutputError
from webarchiver.api.deps import db_session
from webarchiver.api.runtime import (
    generated_script_benchmark_dataset_service,
    generated_script_file_service,
    generated_script_run_service,
    generated_script_workflow,
)

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
file_service = generated_script_file_service
run_service = generated_script_run_service
benchmark_dataset_service = generated_script_benchmark_dataset_service
workflow = generated_script_workflow


@router.post("")
def create_generated_script(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    raw_samples = payload.get("samples") or []
    if not isinstance(raw_samples, list):
        raise HTTPException(status_code=400, detail="samples must be a list")
    samples = _normalize_samples(raw_samples)
    trial_urls = _normalize_trial_urls(payload.get("trial_urls"))
    benchmark_dataset_id = _optional_int(payload.get("benchmark_dataset_id"))
    summarize_samples = _optional_bool(payload.get("summarize_samples"), field_name="summarize_samples")
    try:
        return workflow.create_and_optionally_trial(
            db,
            samples=samples,
            suggested_script_name=str(payload.get("suggested_script_name") or "").strip() or None,
            apex_domain=str(payload.get("apex_domain") or "").strip().lower() or None,
            trial_urls=trial_urls,
            benchmark_dataset_id=benchmark_dataset_id,
            summarize_samples=summarize_samples,
        )
    except LLMProviderOutputError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": "ai_provider_invalid_output", "message": str(exc)},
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


@router.post("/benchmark-datasets")
def create_benchmark_dataset(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    urls = payload.get("urls") or []
    if not isinstance(urls, list):
        raise HTTPException(status_code=400, detail="urls must be a list")
    normalized_urls = _normalize_benchmark_urls(urls)
    metadata = payload.get("metadata")
    return benchmark_dataset_service.create_dataset(
        db,
        name=name,
        urls=normalized_urls,
        apex_domain=str(payload.get("apex_domain") or "").strip().lower() or None,
        description=str(payload.get("description") or "").strip() or None,
        source=str(payload.get("source") or "").strip() or "manual",
        metadata=metadata if isinstance(metadata, dict) else None,
    )


@router.get("/runs")
def list_generated_script_runs(limit: int = 20, db: Session = Depends(db_session)) -> dict[str, object]:
    return run_service.list_generated_script_runs(db, limit=_bounded_limit(limit))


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


def _bounded_limit(value: int) -> int:
    if value < 1 or value > 100:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 100")
    return value


def _optional_bool(value: object, *, field_name: str) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise HTTPException(status_code=400, detail=f"{field_name} must be a boolean")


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
