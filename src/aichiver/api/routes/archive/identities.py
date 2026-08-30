from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.pagination import (
    CursorError,
    cursor_http_error,
    cursor_int,
    decode_cursor,
    encode_cursor,
)
from aichiver.api.routes.archive.schemas import capture_graph_http_error
from aichiver.application.archive import queries as archive_queries
from aichiver.replay.capture_lookup import (
    ReplayGraphError,
    ReplaySelection,
    capture_selections,
)


router = APIRouter()
_CURSOR_SCOPE = "archive-url-identities"


@router.get("/urls")
def search_url_identities(
    q: str = "",
    capture_kind: str = "all",
    http_status: int | None = None,
    from_second: int | None = Query(default=None, ge=0),
    to_second: int | None = Query(default=None, ge=0),
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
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
        "capture_kind": capture_kind,
        "http_status": http_status,
        "from_second": from_second,
        "to_second": to_second,
    }
    try:
        if cursor:
            key = decode_cursor(cursor, _CURSOR_SCOPE, filters=filters)
            positions = {
                "get": cursor_int(key, "get"),
                "post": cursor_int(key, "post"),
            }
        else:
            positions = {"get": 0, "post": 0}
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    candidates: list[archive_queries.UrlIdentityCandidate] = []
    try:
        if capture_kind in {"all", "get"}:
            candidates.extend(
                archive_queries.url_identity_candidates(
                    db,
                    kind="get",
                    after_id=positions["get"],
                    search=search,
                    http_status=http_status,
                    from_second=from_second,
                    to_second=to_second,
                    limit=limit,
                )
            )
        if capture_kind in {"all", "post"}:
            candidates.extend(
                archive_queries.url_identity_candidates(
                    db,
                    kind="post",
                    after_id=positions["post"],
                    search=search,
                    http_status=http_status,
                    from_second=from_second,
                    to_second=to_second,
                    limit=limit,
                )
            )
    except archive_queries.ArchiveQueryError as exc:
        raise capture_graph_http_error(exc) from exc
    selections = _verified_url_candidate_selections(db, candidates)
    candidates.sort(key=lambda item: (item.url_id, item.kind))
    page = candidates[:limit]
    next_positions = dict(positions)
    for item in page:
        next_positions[item.kind] = item.url_id
    return {
        "items": [
            _url_identity_item(item, selections[(item.kind, item.capture_id)])
            for item in page
        ],
        "has_more": len(candidates) > limit,
        "next_cursor": (
            encode_cursor(_CURSOR_SCOPE, next_positions, filters=filters)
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
    }
    if candidate.kind == "post":
        item["request_content_type_code"] = selection.url.request_content_type_code
    return item


def _verified_url_candidate_selections(
    db: Session,
    candidates: list[archive_queries.UrlIdentityCandidate],
) -> dict[tuple[str, int], ReplaySelection]:
    verified: dict[tuple[str, int], ReplaySelection] = {}
    try:
        for kind in ("get", "post"):
            kind_candidates = [item for item in candidates if item.kind == kind]
            if not kind_candidates:
                continue
            capture_ids = [item.capture_id for item in kind_candidates]
            selections = capture_selections(
                db,
                capture_kind=kind,
                capture_ids=capture_ids,
            )
            if len(selections) != len(kind_candidates):
                raise ReplayGraphError("Capture verifier returned an incomplete page")
            for candidate, selection in zip(
                kind_candidates,
                selections,
                strict=True,
            ):
                capture_id = archive_queries.validate_archive_integer_id(
                    candidate.capture_id,
                    "Capture id",
                )
                archive_queries.validate_archive_selection(
                    selection,
                    kind=kind,
                    capture_id=capture_id,
                    url_ids={
                        archive_queries.validate_archive_integer_id(
                            candidate.url_id,
                            "URL id",
                        )
                    },
                    original_url=candidate.original_url,
                )
                key = kind, capture_id
                if key in verified:
                    raise ReplayGraphError("duplicate archive Capture candidate")
                verified[key] = selection
        return verified
    except (ReplayGraphError, TypeError, ValueError, OverflowError) as exc:
        raise capture_graph_http_error(exc) from exc

__all__ = ["router", "search_url_identities"]
