from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import search_service

router = APIRouter(prefix="/api/search", tags=["search"])
service = search_service


@router.get("")
def search(query: str = Query(default="", alias="q"), db: Session = Depends(db_session)) -> dict[str, object]:
    return {"query": query, "items": service.search_captures(db, query_text=query)}
