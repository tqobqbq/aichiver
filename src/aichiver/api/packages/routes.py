from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.pagination import (
    CursorError,
    cursor_http_error,
    cursor_int,
    decode_cursor,
    encode_cursor,
)
from aichiver.api.packages.dependencies import console_errors, console_service
from aichiver.api.packages.schemas import (
    PackageId,
    PackageStatus,
    SourceOffset,
    SourceListLimit,
    SourceContentLimit,
)
from aichiver.packages.console.contracts import DEFAULT_CONTENT_PAGE_BYTES
from aichiver.packages.console.service import SiteAiConsoleService

router = APIRouter()


@router.get("/packages")
def list_packages(
    status: PackageStatus | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    filters = {"status": status}
    try:
        before_id = (
            cursor_int(decode_cursor(cursor, "site-ai-packages", filters=filters), "package_id", minimum=None)
            if cursor else None
        )
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    with console_errors():
        page = service.list_packages(db, status=status, before_id=before_id, limit=limit)
    payload = page.payload()
    payload["next_cursor"] = (
        encode_cursor(
            "site-ai-packages",
            {"package_id": page.next_id},
            filters=filters,
        )
        if page.next_id is not None
        else None
    )
    return payload


@router.get("/packages/{package_id}")
def get_package(
    package_id: PackageId,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.package(db, package_id)


@router.get("/packages/{package_id}/files")
def list_package_files(
    package_id: PackageId,
    offset: SourceOffset = 0,
    limit: SourceListLimit = 100,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.package_files(db, package_id=package_id, offset=offset, limit=limit)


@router.get("/packages/{package_id}/files/{relative_path:path}")
def get_package_file(
    package_id: PackageId,
    relative_path: str,
    offset: SourceOffset = 0,
    limit: SourceContentLimit = DEFAULT_CONTENT_PAGE_BYTES,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.package_file(
            db, package_id=package_id, relative_path=relative_path, offset=offset, limit=limit,
        )


@router.delete("/packages/{package_id}")
def delete_package(
    package_id: PackageId, service: SiteAiConsoleService = Depends(console_service)
) -> dict[str, object]:
    with console_errors():
        return service.delete_package(package_id=package_id)


__all__ = ["router"]
