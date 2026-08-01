from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.application.llm_jobs import LlmJobError, llm_job_service


router = APIRouter(prefix="/api/llm-jobs", tags=["llm-jobs"])


@router.get("")
def list_jobs(
    before_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return llm_job_service.list(db, before_id=before_id, limit=limit)


@router.post("")
def submit_job(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return llm_job_service.submit(
            db,
            target=str(payload.get("target") or ""),
            instruction=str(payload.get("instruction") or ""),
            submitted_by=str(payload.get("submitted_by") or "operator"),
        )
    except (LlmJobError, FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{job_id}")
def job_detail(job_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return llm_job_service.detail(db, job_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{job_id}/artifacts/{name}")
def job_artifact(job_id: int, name: str, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return llm_job_service.artifact(db, job_id, name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LlmJobError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{job_id}/apply")
def apply_job(job_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    return _mutation(lambda: llm_job_service.apply(db, job_id))


@router.post("/{job_id}/reject")
def reject_job(job_id: int, payload: dict[str, object] | None = None, db: Session = Depends(db_session)) -> dict[str, object]:
    note = str((payload or {}).get("note") or "")
    return _mutation(lambda: llm_job_service.reject(db, job_id, note=note))


@router.post("/{job_id}/cancel")
def cancel_job(job_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    return _mutation(lambda: llm_job_service.cancel(db, job_id))


@router.post("/{job_id}/retry")
def retry_job(job_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    return _mutation(lambda: llm_job_service.retry(db, job_id))


def _mutation(call):
    try:
        return call()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (LlmJobError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
