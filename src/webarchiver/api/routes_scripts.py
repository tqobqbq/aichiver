from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import ScriptGovernanceError, archive_service, script_governance_service
from webarchiver.db.models import CrawlerScript

router = APIRouter(prefix="/api/scripts", tags=["scripts"])
service = archive_service
governance_service = script_governance_service


@router.get("")
def list_scripts(db: Session = Depends(db_session)) -> dict[str, list]:
    items = db.query(CrawlerScript).order_by(CrawlerScript.id.asc()).all()
    return {
        "items": [
            {
                "id": item.id,
                "script_path": item.script_path,
                "status": item.status.value,
                "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None,
                "review_note": item.review_note,
                "is_active": item.is_active,
            }
            for item in items
        ]
    }


@router.get("/{script_id}/trials")
def script_trials(script_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return governance_service.get_script_trial_summary(db, script_id)
    except ScriptGovernanceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{script_id}/summary")
def script_summary(script_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise HTTPException(status_code=404, detail="script not found")
    router_map = governance_service.get_router_map()
    mapped_domains = [domain for domain, target in router_map.items() if target.endswith(script.script_path.split('/scripts/', 1)[-1])]
    summary = governance_service.get_script_trial_summary(db, script_id)
    summary["mapped_domains"] = mapped_domains
    summary["is_active"] = script.is_active
    return summary


@router.post("/{script_id}/review")
def approve_script(script_id: int, payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    review_note = payload.get("review_note")
    activate = bool(payload.get("activate", False))
    try:
        return governance_service.review_script(
            db,
            script_id=script_id,
            review_note=review_note if isinstance(review_note, str) else None,
            activate=activate,
        )
    except ScriptGovernanceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{script_id}/enable-ddl")
def enable_script_ddl(script_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise HTTPException(status_code=404, detail="script not found")
    if not governance_service.can_enable_real_ddl(db, script_id):
        raise HTTPException(status_code=409, detail="script has not passed trial gate")
    module = governance_service.load_script_module(script.script_path)
    result = module.apply_schema(workspace_id=0, script_id=script_id)
    return {"script_id": script_id, "ddl_enabled": True, "result": result}


@router.post("/{script_id}/trial-batch")
def run_script_trial_batch(script_id: int, payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    urls = payload.get("urls") or []
    if not isinstance(urls, list) or not urls:
        raise HTTPException(status_code=400, detail="urls must be a non-empty list")
    results = []
    for url in urls:
        if not isinstance(url, str) or not url.strip():
            continue
        result = service.capture_url_with_script(db, url=url.strip(), script_id=script_id)
        results.append(result)
    summary = governance_service.get_script_trial_summary(db, script_id)
    return {"script_id": script_id, "trial_results": results, "count": len(results), "trial_summary": summary}
