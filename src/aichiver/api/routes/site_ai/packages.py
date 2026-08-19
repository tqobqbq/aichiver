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
from aichiver.api.routes.site_ai.dependencies import console_http_error, console_service
from aichiver.api.routes.site_ai.schemas import PackageId, PackageStatus
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.site_ai.console.contracts import (
    DEFAULT_CONTENT_PAGE_BYTES,
    MAX_CONTENT_PAGE_BYTES,
    MAX_FILE_LIST_PAGE,
)
from aichiver.site_ai.console.errors import ConsoleError
from aichiver.site_ai.console.service import SiteAiConsoleService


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
        key = (
            decode_cursor(cursor, "site-ai-packages", filters=filters)
            if cursor
            else None
        )
        before_id = (
            cursor_int(
                key,
                "package_id",
                minimum=SIGNED_INT32_MIN,
                maximum=SIGNED_INT32_MAX,
            )
            if key is not None
            else None
        )
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    try:
        page = service.list_packages(
            db,
            status=status,
            before_id=before_id,
            limit=limit,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc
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
    try:
        return service.package(db, package_id)
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.get("/packages/{package_id}/files")
def list_package_files(
    package_id: PackageId,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=MAX_FILE_LIST_PAGE),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.package_files(
            db,
            package_id=package_id,
            offset=offset,
            limit=limit,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


@router.get("/packages/{package_id}/files/{relative_path:path}")
def get_package_file(
    package_id: PackageId,
    relative_path: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(
        default=DEFAULT_CONTENT_PAGE_BYTES,
        ge=4,
        le=MAX_CONTENT_PAGE_BYTES,
    ),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    try:
        return service.package_file(
            db,
            package_id=package_id,
            relative_path=relative_path,
            offset=offset,
            limit=limit,
        )
    except ConsoleError as exc:
        raise console_http_error(exc) from exc


__all__ = ["router"]
