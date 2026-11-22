from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from aichiver.api.archive.schemas import archive_page_position, verified_capture_page
from aichiver.api.deps import db_session
from aichiver.api.pagination import (
    decode_cursor,
    encode_cursor,
)
from aichiver.archive import queries as archive_queries
from aichiver.archive.replay.capture_lookup import ReplaySelection
from aichiver.artifact_locator import artifact_id_wire
from aichiver.capture_identity import (
    capture_duration,
    capture_finished_at,
    capture_id_wire,
)
from aichiver.db.list_search import SearchMode
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN, SIGNED_INT64_MAX
from aichiver.time import unix_seconds

router = APIRouter()


def _history_item(selection: ReplaySelection) -> dict[str, object]:
    row = selection.capture
    finished_at = capture_finished_at(int(row.id))
    duration = capture_duration(int(row.id))
    item: dict[str, object] = {
        "kind": selection.kind,
        "id": capture_id_wire(int(row.id)),
        "url_id": row.url_id,
        "url": selection.original_url,
        "http_status": row.http_status,
        "final_url": row.final_url_override or selection.original_url,
        "started_at": unix_seconds(finished_at - duration),
        "finished_at": selection.capture_second,
        "duration_seconds": duration.total_seconds(),
        "content_type_code": row.content_type_code,
        "error_kind": row.error_kind,
        "error_message": row.error_message,
    }
    if selection.kind == "get":
        item["artifact_id"] = None if row.artifact_id is None else artifact_id_wire(int(row.artifact_id))
        return item
    request_artifact = selection.request_artifact
    item.update(
        {
            "response_artifact_id": (None if row.response_artifact_id is None
                                     else artifact_id_wire(int(row.response_artifact_id))),
            "request_artifact_id": artifact_id_wire(int(row.request_artifact_id)),
            "request_content_type": selection.request_content_type,
            "request_body_digest": request_artifact.content_hash.hex(),
            "request_body_size": request_artifact.size_bytes,
        }
    )
    return item


@router.get("/captures")
def list_captures(
    capture_kind: Literal["all", "get", "post"] = "all",
    url_id: int | None = Query(default=None, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
    apex_domain_id: int | None = Query(default=None, ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX),
    q: str = Query(default="", max_length=4096),
    match: SearchMode = "exact",
    http_status: int | None = Query(default=None, ge=100, le=599),
    from_second: int | None = Query(default=None, ge=0),
    to_second: int | None = Query(default=None, ge=0),
    cursor: str | None = None,
    offset: int = Query(default=0, ge=0, le=2147483647),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    filters = {
        "capture_kind": capture_kind, "url_id": url_id, "apex_domain_id": apex_domain_id,
        "q": q.strip(), "match": match, "http_status": http_status,
        "from_second": from_second, "to_second": to_second,
    }
    before = archive_page_position(
        decode_cursor(cursor, "captures", filters=filters), minimum=0, maximum=SIGNED_INT64_MAX,
    ) if cursor else None
    kinds = [kind for kind in ("get", "post") if capture_kind in {"all", kind}]
    rows = archive_queries.capture_candidates(
        db, kinds=kinds, before=before, offset=offset, limit=limit,
        q=q.strip(), match=match, url_id=url_id, apex_domain_id=apex_domain_id,
        http_status=http_status, from_second=from_second, to_second=to_second,
    )
    selected = rows[:limit]
    verified = {(kind, selection.capture.id): selection for kind in kinds for selection in verified_capture_page(
        db, kind=kind, expected=[(row.id, row.url_id) for row in selected if row.kind == kind],
    )}
    has_more = len(rows) > limit
    return {
        "items": [_history_item(verified[row.kind, row.id]) for row in selected],
        "has_more": has_more,
        "next_cursor": encode_cursor("captures", {"id": selected[-1].id, "kind": selected[-1].kind}, filters=filters) if has_more else None,
    }


__all__ = ["router"]
