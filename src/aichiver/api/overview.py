from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.api.readiness import runtime_readiness_snapshot

router = APIRouter(prefix="/api/overview", tags=["overview"])


@router.get("/operator")
def operator_dashboard(
    request: Request, refresh: bool = False, db: Session = Depends(db_session),
) -> dict[str, object]:
    """Compose live readiness and runtime facts with shared display counts."""

    resources = app_resources(request)
    return {
        **runtime_readiness_snapshot(resources, db),
        "counts": resources.display_counts.read(db, refresh=refresh).to_payload(),
    }
