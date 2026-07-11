from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import review_dashboard_service

router = APIRouter(prefix="/api/review-dashboard", tags=["review-dashboard"])
service = review_dashboard_service


@router.get("/{script_id}")
def review_dashboard(
    script_id: int,
    apex_domain_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.build_review_dashboard(db, script_id, apex_domain_id=apex_domain_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="script not found") from exc
