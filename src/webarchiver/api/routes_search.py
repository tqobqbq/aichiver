from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.search.service import search_captures

router = APIRouter(prefix="/api/search", tags=["search"])


@router.get("")
def search(query: str = Query(default="", alias="q"), db: Session = Depends(db_session)) -> dict[str, object]:
    return {"query": query, "items": search_captures(db, query_text=query)}
