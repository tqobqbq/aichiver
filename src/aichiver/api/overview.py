from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.application.platform.overview import site_ai_package_rows
from aichiver.application.platform.readiness import build_readiness_snapshot

router = APIRouter(prefix="/api/overview", tags=["overview"])


@router.get("/operator")
def operator_dashboard(
    request: Request, refresh: bool = False, db: Session = Depends(db_session),
) -> dict[str, object]:
    """Compose live readiness facts with shared, short-lived display counts."""

    resources = app_resources(request)
    readiness = build_readiness_snapshot(db, storage=resources.script_resources.storage)
    schema = readiness["db_schema"]
    return {
        "schema": {
            "status": schema["status"],
            "revision": schema["current_revision"],
            "expected_revision": schema["expected_revision"],
            "reasons": schema["reasons"],
        },
        "execution_readiness": readiness["execution_readiness"],
        "counts": resources.display_counts.read(db, refresh=refresh).to_payload(),
        "site_ai": {"packages": site_ai_package_rows(db)},
    }
