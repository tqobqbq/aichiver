from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import generated_script_file_service, generated_script_run_service, generated_script_workflow

router = APIRouter(prefix="/api/generated-scripts", tags=["generated-scripts"])
file_service = generated_script_file_service
run_service = generated_script_run_service
workflow = generated_script_workflow


@router.post("")
def create_generated_script(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    samples = payload.get("samples") or []
    if not isinstance(samples, list):
        raise HTTPException(status_code=400, detail="samples must be a list")
    trial_urls = payload.get("trial_urls") or []
    if trial_urls and not isinstance(trial_urls, list):
        raise HTTPException(status_code=400, detail="trial_urls must be a list")
    return workflow.create_and_optionally_trial(
        db,
        samples=samples,
        suggested_script_name=str(payload.get("suggested_script_name") or "").strip() or None,
        apex_domain=str(payload.get("apex_domain") or "").strip().lower() or None,
        trial_urls=[str(item) for item in trial_urls] if trial_urls else None,
    )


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
