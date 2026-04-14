from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import GetCapture, PostCapture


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
    items: list[dict] = []
    for row, kind in [(item, "get") for item in get_rows] + [(item, "post") for item in post_rows]:
        haystack = " ".join(part for part in [row.final_url or "", row.error_message or ""] if part).lower()
        if needle and needle not in haystack:
            continue
        items.append(
            {
                "capture_id": row.id,
                "capture_kind": kind,
                "captured_at": row.finished_at.isoformat() if row.finished_at else None,
                "final_url": row.final_url,
                "http_status": row.http_status,
            }
        )
    return items
