from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.archive.schemas import archive_page_position, verified_capture_page
from aichiver.api.deps import db_session
from aichiver.api.pagination import decode_cursor, encode_cursor
from aichiver.archive import queries as archive_queries
from aichiver.archive.replay.capture_lookup import (
    ReplaySelection,
)
from aichiver.db.list_search import SearchMode
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN

router = APIRouter()
_CURSOR_SCOPE = "archive-url-identities"


@router.get("/urls")
def search_url_identities(
    q: str = Query(default="", max_length=4096),
    capture_kind: str = "all",
    http_status: int | None = None,
    from_second: int | None = Query(default=None, ge=0),
    to_second: int | None = Query(default=None, ge=0),
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=2147483647),
    match: SearchMode = "exact",
    db: Session = Depends(db_session),
) -> dict[str, object]:
    if capture_kind not in {"all", "get", "post"}:
        raise HTTPException(
            status_code=400,
            detail="capture_kind must be all, get, or post",
        )
    search = q.strip()
    filters = {
        "search": search,
        "match": match,
        "capture_kind": capture_kind,
        "http_status": http_status,
        "from_second": from_second,
        "to_second": to_second,
    }
    before = archive_page_position(
        decode_cursor(cursor, _CURSOR_SCOPE, filters=filters),
        minimum=SIGNED_INT32_MIN, maximum=SIGNED_INT32_MAX,
    ) if cursor else None
    candidates = archive_queries.url_identity_page(
        db, kinds=[kind for kind in ("get", "post") if capture_kind in {"all", kind}],
        before=before, offset=offset, limit=limit, search=search, match=match,
        http_status=http_status, from_second=from_second, to_second=to_second,
    )
    page = candidates[:limit]
    selections = _verified_url_candidate_selections(db, page)
    return {
        "items": [
            _url_identity_item(item, selections[(item.kind, item.capture_id)])
            for item in page
        ],
        "has_more": len(candidates) > limit,
        "next_cursor": (
            encode_cursor(_CURSOR_SCOPE, {"id": page[-1].url_id, "kind": page[-1].kind}, filters=filters)
            if len(candidates) > limit
            else None
        ),
    }


def _url_identity_item(
    candidate: archive_queries.UrlIdentityCandidate,
    selection: ReplaySelection,
) -> dict[str, object]:
    item: dict[str, object] = {
        "kind": candidate.kind,
        "id": candidate.url_id,
        "url": selection.original_url,
        "capture_id": str(candidate.capture_id),
        "finished_at": selection.capture_second,
        "http_status": selection.capture.http_status,
        "error_kind": selection.capture.error_kind,
    }
    if candidate.kind == "post":
        item["request_content_type"] = selection.request_content_type
    return item


def _verified_url_candidate_selections(
    db: Session,
    candidates: list[archive_queries.UrlIdentityCandidate],
) -> dict[tuple[str, int], ReplaySelection]:
    verified: dict[tuple[str, int], ReplaySelection] = {}
    for kind in ("get", "post"):
        expected = [
            (item.capture_id, item.url_id)
            for item in candidates if item.kind == kind
        ]
        if expected:
            selections = verified_capture_page(db, kind=kind, expected=expected)
            verified.update(((kind, selection.capture.id), selection) for selection in selections)
    return verified


__all__ = ["router", "search_url_identities"]
