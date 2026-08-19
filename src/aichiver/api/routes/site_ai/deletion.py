from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.routes.site_ai.dependencies import console_http_error, console_service
from aichiver.api.routes.site_ai.schemas import DeletePackageRequest, PackageId
from aichiver.site_ai.console.errors import ConsoleError
from aichiver.site_ai.console.service import SiteAiConsoleService


router = APIRouter()


@router.post("/packages/{package_id}/delete", status_code=202)
def delete_package(
    package_id: PackageId,
    request: DeletePackageRequest,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.start_delete(
            db,
            package_id=package_id,
            replacements=request.replacements,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


__all__ = ["router"]
