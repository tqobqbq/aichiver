from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.models import CaptureSearchDocument, CrawlProxy, GetCapture, PostCapture, Url

router = APIRouter(prefix="/api/tables", tags=["tables"])


def _iso(value: object) -> object:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _capture_rows(db: Session, limit: int) -> list[dict[str, object]]:
    get_rows = db.query(GetCapture).filter(GetCapture.is_deleted.is_(False)).order_by(GetCapture.id.desc()).limit(limit).all()
    post_rows = db.query(PostCapture).filter(PostCapture.is_deleted.is_(False)).order_by(PostCapture.id.desc()).limit(limit).all()
    rows: list[dict[str, object]] = [
        {
            "kind": "get",
            "id": row.id,
            "final_url": row.final_url,
            "http_status": row.http_status,
            "script_id": row.script_id,
            "finished_at": _iso(row.finished_at),
        }
        for row in get_rows
    ]
    rows.extend(
        {
            "kind": "post",
            "id": row.id,
            "final_url": row.final_url,
            "http_status": row.http_status,
            "script_id": row.script_id,
            "finished_at": _iso(row.finished_at),
        }
        for row in post_rows
    )
    return rows[:limit]


def _search_document_rows(db: Session, limit: int) -> list[dict[str, object]]:
    rows = db.query(CaptureSearchDocument).order_by(CaptureSearchDocument.id.desc()).limit(limit).all()
    return [
        {
            "id": row.id,
            "capture_kind": row.capture_kind,
            "capture_id": row.capture_id,
            "final_url": row.final_url,
            "http_status": row.http_status,
            "captured_at": _iso(row.captured_at),
        }
        for row in rows
    ]


def _frontier_url_rows(db: Session, limit: int) -> list[dict[str, object]]:
    rows = db.query(Url).filter(Url.is_deleted.is_(False)).order_by(Url.id.desc()).limit(limit).all()
    return [
        {
            "id": row.id,
            "original_url": row.original_url,
            "last_http_status": row.last_http_status,
            "last_capture_id": row.last_capture_id,
            "consecutive_failures": row.consecutive_failures,
            "last_attempted_at": _iso(row.last_attempted_at),
            "last_success_at": _iso(row.last_success_at),
        }
        for row in rows
    ]


def _proxy_rows(db: Session, limit: int) -> list[dict[str, object]]:
    rows = db.query(CrawlProxy).filter(CrawlProxy.is_deleted.is_(False)).order_by(CrawlProxy.id.desc()).limit(limit).all()
    return [
        {
            "id": row.id,
            "label": row.label,
            "is_active": row.is_active,
            "created_at": _iso(row.created_at),
        }
        for row in rows
    ]


_TABLES = {
    "captures": {"label": "Captures", "loader": _capture_rows},
    "search_documents": {"label": "Search Documents", "loader": _search_document_rows},
    "frontier_urls": {"label": "Frontier URLs", "loader": _frontier_url_rows},
    "proxies": {"label": "Proxies", "loader": _proxy_rows},
}


@router.get("")
def list_tables() -> dict[str, list[dict[str, str]]]:
    return {"items": [{"name": name, "label": config["label"]} for name, config in _TABLES.items()]}


@router.get("/{table_name}")
def list_table_rows(
    table_name: str,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    config = _TABLES.get(table_name)
    if config is None:
        raise HTTPException(status_code=404, detail="table not available")
    rows = config["loader"](db, limit)
    return {"table": table_name, "items": rows}
