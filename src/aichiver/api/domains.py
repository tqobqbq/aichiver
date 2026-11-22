from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.packages.dependencies import console_errors, console_service
from aichiver.api.pagination import cursor_int, decode_cursor, encode_cursor
from aichiver.application.domains.discovery import search_apexes
from aichiver.application.domains.service import (
    list_domains,
    list_full_domains,
)
from aichiver.application.domains.service import (
    update_domain_status as set_domain_status,
)
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.list_search import SearchMode
from aichiver.db.models import ApexBlacklistEntry, ApexDomain
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.packages.console.service import SiteAiConsoleService

router = APIRouter(prefix="/api/domains", tags=["domains"])


class DomainStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # JSON sends enum values as strings, not Python enum instances.
    status: ApexDomainStatus = Field(strict=False)


@router.get("")
def list_apex_domains(
    q: str = Query(default="", max_length=255),
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=2147483647),
    match: SearchMode = "exact",
    db: Session = Depends(db_session),
) -> dict[str, object]:
    query_text = q.strip()
    filters = {"q": query_text, "match": match}
    key = decode_cursor(cursor, "apex-domains", filters=filters) if cursor else None
    before = (
        cursor_int(key, "id", minimum=SIGNED_INT32_MIN, maximum=SIGNED_INT32_MAX)
        if key is not None else None
    )
    page, has_more = list_domains(db, query_text=query_text, before=before, limit=limit, offset=offset, match=match)
    next_cursor = None
    if has_more and page:
        next_cursor = encode_cursor(
            "apex-domains",
            {"id": page[-1]["id"]},
            filters=filters,
        )
    return {"items": page, "has_more": has_more, "next_cursor": next_cursor}


@router.get("/full")
def full_domains(
    q: str = Query(default="", max_length=255),
    match: SearchMode = "exact",
    cursor: str | None = None,
    offset: int = Query(default=0, ge=0, le=2147483647),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    filters = {"q": q.strip(), "match": match}
    key = decode_cursor(cursor, "full-domains", filters=filters) if cursor else None
    before = cursor_int(key, "id", minimum=SIGNED_INT32_MIN, maximum=SIGNED_INT32_MAX) if key else None
    items, has_more = list_full_domains(db, query_text=q.strip(), match=match, before=before, offset=offset, limit=limit)
    return {
        "items": items,
        "has_more": has_more,
        "next_cursor": encode_cursor("full-domains", {"id": items[-1]["id"]}, filters=filters) if has_more else None,
    }


@router.get("/search")
def search_authoring_domains(
    q: str = Query(min_length=1, max_length=255),
    limit: int = Query(default=20, ge=1, le=32),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_apexes(db, query=q, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{apex_domain_id}/blacklist")
def blacklist_domain(
    apex_domain_id: int,
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.workflow.blacklist_apex(apex_domain_id)


@router.delete("/{apex_domain_id}/blacklist")
def unblacklist_domain(apex_domain_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    if db.get(ApexDomain, apex_domain_id) is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    entry = db.get(ApexBlacklistEntry, apex_domain_id)
    if entry is not None:
        db.delete(entry)
    db.commit()
    return {"id": apex_domain_id, "blacklisted": False}


@router.post("/{apex_domain_id}/status")
def update_domain_status(
    apex_domain_id: int,
    payload: DomainStatusUpdate,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    receipt = set_domain_status(db, apex_domain_id, payload.status)
    if receipt is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    return receipt

