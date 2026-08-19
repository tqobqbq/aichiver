from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.routes.archive.schemas import (
    capture_graph_http_error,
    decode_cursor,
    encode_cursor,
)
from aichiver.application.archive import queries as archive_queries
from aichiver.artifact_identity import ARTIFACT_HASH_BYTES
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
    cursor_key = _history_cursor_key(decode_cursor(cursor)) if cursor else None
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
            encode_cursor(_history_cursor(page[-1]))
            if len(items) > limit and page
            else None
        ),
        "timemap_url": f"/api/replay/timemap?url={quote(original_url, safe='')}",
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
            "request_body_digest": _content_hash_hex(request_artifact.content_hash),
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
    second = payload.get("second")
    kind = payload.get("kind")
    capture_id = payload.get("id")
    if any(
        isinstance(value, bool) or not isinstance(value, int)
        for value in (second, kind, capture_id)
    ):
        raise HTTPException(status_code=400, detail="invalid history cursor")
    assert isinstance(second, int)
    assert isinstance(kind, int)
    assert isinstance(capture_id, int)
    try:
        parts = unpack_capture_id(capture_id)
        actual_second = unix_seconds(capture_finished_at(capture_id))
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail="invalid history cursor") from exc
    if (
        second < 0
        or kind not in {0, 1}
        or parts.generator_slot != CAPTURE_GENERATOR_SLOT
        or actual_second != second
    ):
        raise HTTPException(status_code=400, detail="invalid history cursor")
    return second, kind, capture_id


def _content_hash_hex(value: object) -> str:
    if (
        isinstance(value, (bytes, bytearray, memoryview))
        and len(value) == ARTIFACT_HASH_BYTES
    ):
        return bytes(value).hex()
    raise TypeError(
        f"Artifact content_hash must be {ARTIFACT_HASH_BYTES}-byte binary data"
    )


__all__ = ["router", "url_capture_history"]
