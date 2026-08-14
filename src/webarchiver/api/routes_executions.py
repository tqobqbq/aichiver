from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.keyset import (
    CursorError,
    cursor_http_error,
    cursor_int,
    decode_cursor,
    datetime_cursor_value,
    encode_cursor,
)
from webarchiver.db.models import GetCapture, GetUrl, PostCapture, PostUrl
from webarchiver.time import unix_seconds

router = APIRouter(prefix="/api/executions", tags=["executions"])


@router.get("/recent")
def recent_executions(
    cursor: str | None = None,
    limit: int = Query(default=40, ge=1, le=100),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        key = decode_cursor(cursor, "recent-executions") if cursor else None
        positions = {
            source: cursor_int(key, f"{source}_max_id")
            for source in _EXECUTION_SOURCES
        } if key is not None else {}
    except CursorError as exc:
        raise cursor_http_error(exc) from exc

    candidates: list[tuple[tuple[int, int, int], str, dict[str, object]]] = []
    sources = (
        ("get", GetCapture, GetUrl, _EXECUTION_KIND_GET),
        ("post", PostCapture, PostUrl, _EXECUTION_KIND_POST),
    )
    for source, model, url_model, kind in sources:
        rows = _execution_rows(db, model, url_model, positions.get(source), limit)
        if source not in positions:
            positions[source] = int(rows[0][0].id) if rows else 0
        for row, url in rows:
            item = _capture_item(row, url=url, kind=source)
            candidates.append((_execution_key(row, kind), source, item))
    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    page = candidates[:limit]
    next_positions = dict(positions)
    for _, source, item in page:
        next_positions[source] = min(next_positions[source], int(item["id"]) - 1)
    next_cursor = None
    if len(candidates) > limit and page:
        next_cursor = encode_cursor(
            "recent-executions",
            {f"{source}_max_id": next_positions[source] for source in _EXECUTION_SOURCES},
        )
    return {
        "items": [item for _, _, item in page],
        "has_more": len(candidates) > limit,
        "next_cursor": next_cursor,
    }


_EXECUTION_KIND_POST = 1
_EXECUTION_KIND_GET = 2
_EXECUTION_SOURCES = ("get", "post")


def _execution_rows(db: Session, model, url_model, max_id: int | None, limit: int) -> list[tuple[object, object]]:
    query = (
        db.query(model, url_model)
        .join(url_model, url_model.id == model.url_id)
        .filter(model.is_deleted.is_(False), url_model.is_deleted.is_(False))
    )
    if max_id is not None:
        query = query.filter(model.id <= max_id)
    return query.order_by(model.id.desc()).limit(limit + 1).all()


def _execution_key(row: object, kind: int) -> tuple[int, int, int]:
    return datetime_cursor_value(row.finished_at), kind, int(row.id)


def _capture_item(row: object, *, url: object, kind: str) -> dict[str, object]:
    return {
        "kind": kind,
        "id": row.id,
        "final_url": row.final_url_override or url.original_url,
        "occurred_at": unix_seconds(row.finished_at),
        "captured_at": unix_seconds(row.finished_at),
    }


@router.get("/frontier-trace")
def frontier_trace(db: Session = Depends(db_session)) -> dict[str, list]:
    rows = (
        db.query(GetUrl)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.last_attempted_at.is_not(None))
        .order_by(GetUrl.last_attempted_at.desc())
        .limit(50)
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "url_id": row.id,
                "url": row.original_url,
                "last_attempted_at": unix_seconds(row.last_attempted_at),
                "last_error_kind": row.last_error_kind,
                "last_capture_id": row.last_capture_id,
                "consecutive_failures": row.consecutive_failures,
                "suppression_reason": row.suppression_reason,
            }
            for row in rows
        ]
    }


@router.get("/trace/{capture_kind}/{capture_id}")
def execution_trace(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    if capture_kind == "get":
        capture = db.query(GetCapture).filter(GetCapture.id == capture_id).one_or_none()
        url_model = GetUrl
    elif capture_kind == "post":
        capture = db.query(PostCapture).filter(PostCapture.id == capture_id).one_or_none()
        url_model = PostUrl
    else:
        capture = None
        url_model = None
    url = db.get(url_model, capture.url_id) if capture is not None and url_model is not None else None
    return {
        "capture": {
            "id": capture.id if capture else None,
            "kind": capture_kind,
            "final_url": (
                capture.final_url_override or url.original_url
                if capture is not None and url is not None
                else None
            ),
            "http_status": capture.http_status if capture else None,
        },
        "frontier_children": [],
    }
