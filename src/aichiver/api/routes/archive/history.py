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
from aichiver.artifact_identity import artifact_content_hash_hex
from aichiver.artifact_locator import artifact_id_wire
from aichiver.capture_identity import (
    CAPTURE_GENERATOR_SLOT,
    capture_duration,
    capture_finished_at,
    capture_id_wire,
    unpack_capture_id,
)
from aichiver.replay.capture_lookup import (
    ReplayGraphError,
    ReplaySelection,
    capture_selections,
    get_url_rows,
)
from aichiver.settings import get_settings
from aichiver.time import unix_seconds
from aichiver.url_identity import canonical_wire_url, replay_url


router = APIRouter()
_CURSOR_SCOPE = "archive-url-history"


@router.get("/history")
def url_capture_history(
    url: str,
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
    original_url = canonical_wire_url(url)
    get_urls = get_url_rows(db, original_url)
    post_urls = archive_queries.post_urls_for_identity(db, original_url)
    if not get_urls and not post_urls:
        raise HTTPException(status_code=404, detail="archived URL identity not found")
    filters = {
        "url": original_url,
        "capture_kind": capture_kind,
        "http_status": http_status,
        "from_second": from_second,
        "to_second": to_second,
    }
    try:
        cursor_key = (
            _history_cursor_key(
                decode_cursor(cursor, _CURSOR_SCOPE, filters=filters)
            )
            if cursor
            else None
        )
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    items: list[dict[str, object]] = []
    if get_urls and capture_kind in {"all", "get"}:
        url_ids = {int(row.id) for row in get_urls}
        capture_ids = archive_queries.history_capture_ids(
            db,
            kind="get",
            url_ids=url_ids,
            kind_order=0,
            http_status=http_status,
            from_second=from_second,
            to_second=to_second,
            before=cursor_key,
            limit=limit,
        )
        selections = _verified_history_selections(
            db,
            kind="get",
            capture_ids=capture_ids,
            url_ids=url_ids,
            original_url=original_url,
        )
        items.extend(_history_items(selections))
    if post_urls and capture_kind in {"all", "post"}:
        url_ids = {int(row.id) for row in post_urls}
        capture_ids = archive_queries.history_capture_ids(
            db,
            kind="post",
            url_ids=url_ids,
            kind_order=1,
            http_status=http_status,
            from_second=from_second,
            to_second=to_second,
            before=cursor_key,
            limit=limit,
        )
        selections = _verified_history_selections(
            db,
            kind="post",
            capture_ids=capture_ids,
            url_ids=url_ids,
            original_url=original_url,
        )
        items.extend(_history_items(selections))
    for item in items:
        second = item.get("finished_at")
        item["replay_url"] = (
            replay_url(get_settings().app_origin, int(second), original_url)
            if isinstance(second, int)
            else None
        )
    items.sort(key=_history_key, reverse=True)
    page = items[:limit]
    return {
        "url": original_url,
        "identities": {
            "get_url_ids": sorted(row.id for row in get_urls),
            "post_url_ids": sorted(row.id for row in post_urls),
        },
        "items": page,
        "has_more": len(items) > limit,
        "next_cursor": (
            encode_cursor(
                _CURSOR_SCOPE,
                _history_cursor(page[-1]),
                filters=filters,
            )
            if len(items) > limit and page
            else None
        ),
    }


def _history_item(selection: ReplaySelection) -> dict[str, object]:
    row = selection.capture
    finished_at = capture_finished_at(int(row.id))
    item: dict[str, object] = {
        "kind": selection.kind,
        "id": capture_id_wire(int(row.id)),
        "url_id": row.url_id,
        "http_status": row.http_status,
        "final_url": row.final_url_override or selection.original_url,
        "started_at": unix_seconds(finished_at - capture_duration(int(row.id))),
        "finished_at": selection.capture_second,
        "content_type_code": row.content_type_code,
    }
    if selection.kind == "get":
        item["artifact_id"] = artifact_id_wire(int(row.artifact_id))
        return item
    request_artifact = selection.request_artifact
    request_content_type = selection.request_content_type
    if request_artifact is None or request_content_type is None:
        raise ReplayGraphError("POST request graph is incomplete")
    item.update(
        {
            "response_artifact_id": artifact_id_wire(int(row.response_artifact_id)),
            "request_artifact_id": artifact_id_wire(int(row.request_artifact_id)),
            "request_content_type": request_content_type,
            "request_body_digest": artifact_content_hash_hex(
                request_artifact.content_hash
            ),
            "request_body_size": request_artifact.size_bytes,
        }
    )
    return item


def _history_items(
    selections: list[ReplaySelection],
) -> list[dict[str, object]]:
    try:
        return [_history_item(selection) for selection in selections]
    except (ReplayGraphError, TypeError, ValueError, OverflowError) as exc:
        raise capture_graph_http_error(exc) from exc


def _verified_history_selections(
    db: Session,
    *,
    kind: str,
    capture_ids: list[int],
    url_ids: set[int],
    original_url: str,
) -> list[ReplaySelection]:
    try:
        selections = capture_selections(
            db,
            capture_kind=kind,
            capture_ids=capture_ids,
        )
        if len(selections) != len(capture_ids):
            raise ReplayGraphError("Capture verifier returned an incomplete page")
        for capture_id, selection in zip(capture_ids, selections, strict=True):
            archive_queries.validate_archive_selection(
                selection,
                kind=kind,
                capture_id=capture_id,
                url_ids=url_ids,
                original_url=original_url,
            )
        return selections
    except (ReplayGraphError, TypeError, ValueError, OverflowError) as exc:
        raise capture_graph_http_error(exc) from exc


def _history_key(item: dict[str, object]) -> tuple[int, int, int]:
    return (
        int(item.get("finished_at") or -1),
        1 if item["kind"] == "post" else 0,
        int(item["id"]),
    )


def _history_cursor(item: dict[str, object]) -> dict[str, object]:
    second, kind, identifier = _history_key(item)
    return {"second": second, "kind": kind, "id": identifier}


def _history_cursor_key(payload: dict[str, object]) -> tuple[int, int, int]:
    second = cursor_int(payload, "second")
    kind = cursor_int(payload, "kind", maximum=1)
    capture_id = cursor_int(payload, "id")
    try:
        parts = unpack_capture_id(capture_id)
        actual_second = unix_seconds(capture_finished_at(capture_id))
    except (TypeError, ValueError, OverflowError) as exc:
        raise CursorError(
            "The cursor has an invalid Capture identity. Reload the list from the first page."
        ) from exc
    if (
        parts.generator_slot != CAPTURE_GENERATOR_SLOT
        or actual_second != second
    ):
        raise CursorError(
            "The cursor has an invalid Capture identity. Reload the list from the first page."
        )
    return second, kind, capture_id


__all__ = ["router", "url_capture_history"]
