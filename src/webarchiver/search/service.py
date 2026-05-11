from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import GetCapture, PostCapture, Url


def _value_text(value: object) -> str | None:
    if value is None:
        return None
    enum_value = getattr(value, "value", value)
    return str(enum_value)


def _url_rows_by_id(db: Session, rows: list[object]) -> dict[int, Url]:
    url_ids = {row.url_id for row in rows if getattr(row, "url_id", None) is not None}
    if not url_ids:
        return {}
    return {row.id: row for row in db.query(Url).filter(Url.id.in_(url_ids)).all()}


def search_captures(db: Session, query_text: str) -> list[dict]:
    needle = query_text.lower().strip()
    get_rows = (
        db.query(GetCapture)
        .filter(GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc().nullslast())
        .limit(200)
        .all()
    )
    post_rows = (
        db.query(PostCapture)
        .filter(PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc().nullslast())
        .limit(200)
        .all()
    )
    rows_with_kind = [(item, "get") for item in get_rows] + [(item, "post") for item in post_rows]
    url_rows = _url_rows_by_id(db, [row for row, _kind in rows_with_kind])
    items: list[dict] = []
    for row, kind in rows_with_kind:
        url_row = url_rows.get(row.url_id)
        haystack = " ".join(
            part
            for part in [
                _value_text(row.final_url),
                _value_text(row.http_status),
                _value_text(row.status),
                _value_text(url_row.original_url) if url_row else None,
                _value_text(url_row.last_http_status) if url_row else None,
                _value_text(url_row.last_error_kind) if url_row else None,
            ]
            if part
        ).lower()
        if needle and needle not in haystack:
            continue
        items.append(
            {
                "capture_id": row.id,
                "capture_kind": kind,
                "captured_at": row.finished_at.isoformat() if row.finished_at else None,
                "final_url": row.final_url,
                "http_status": row.http_status,
                "original_url": url_row.original_url if url_row else None,
                "last_http_status": url_row.last_http_status if url_row else None,
                "last_error_kind": url_row.last_error_kind if url_row else None,
            }
        )
    return items
