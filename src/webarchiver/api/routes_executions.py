from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session, load_only

from webarchiver.api.deps import db_session
from webarchiver.api.failures import raise_http_failure
from webarchiver.api.keyset import (
    CursorError,
    cursor_http_error,
    cursor_int,
    decode_cursor,
    datetime_cursor_value,
    encode_cursor,
)
from webarchiver.capture_identity import (
    capture_finished_at,
    capture_id_wire,
    parse_capture_id_wire,
)
from webarchiver.db.models import (
    GetCapture,
    PostCapture,
)
from webarchiver.replay.capture_lookup import (
    ReplayGraphError,
    ReplaySelection,
    capture_selection,
    capture_selections,
)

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
        ("get", GetCapture, _EXECUTION_KIND_GET),
        ("post", PostCapture, _EXECUTION_KIND_POST),
    )
    try:
        for source, model, kind in sources:
            selections = _execution_selections(
                db,
                capture_kind=source,
                model=model,
                max_id=positions.get(source),
                limit=limit,
            )
            if source not in positions:
                positions[source] = (
                    int(selections[0].capture.id) if selections else 0
                )
            for selection in selections:
                item = _capture_item(selection)
                candidates.append(
                    (_execution_key(selection.capture, kind), source, item)
                )
    except ReplayGraphError as exc:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
            exc=exc,
        )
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


def _execution_selections(
    db: Session,
    *,
    capture_kind: str,
    model,
    max_id: int | None,
    limit: int,
) -> list[ReplaySelection]:
    query = db.query(model).options(load_only(model.id))
    if max_id is not None:
        query = query.filter(model.id <= max_id)
    capture_ids = [
        int(row.id)
        for row in query.order_by(model.id.desc()).limit(limit + 1).all()
    ]
    try:
        return capture_selections(
            db,
            capture_kind=capture_kind,
            capture_ids=capture_ids,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ReplayGraphError(
            f"recent {capture_kind} Capture identity is invalid"
        ) from exc


def _execution_key(row: object, kind: int) -> tuple[int, int, int]:
    return datetime_cursor_value(capture_finished_at(int(row.id))), kind, int(row.id)


def _capture_item(selection: ReplaySelection) -> dict[str, object]:
    row = selection.capture
    return {
        "kind": selection.kind,
        "id": capture_id_wire(int(row.id)),
        "final_url": row.final_url_override or selection.original_url,
        "occurred_at": selection.capture_second,
        "captured_at": selection.capture_second,
    }


@router.get("/trace/{capture_kind}/{capture_id}")
def execution_trace(capture_kind: str, capture_id: str, db: Session = Depends(db_session)) -> dict[str, object]:
    if capture_kind not in {"get", "post"}:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="unsupported_capture_kind",
            next_action="fix_request",
        )
    try:
        parsed_capture_id = parse_capture_id_wire(capture_id)
        selection = capture_selection(
            db,
            capture_kind=capture_kind,
            capture_id=parsed_capture_id,
        )
    except ReplayGraphError as exc:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
            exc=exc,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_capture_id",
            next_action="fix_request",
            exc=exc,
        )
    if selection is None:
        raise_http_failure(
            404,
            error_kind="not_found",
            reason="capture_not_found",
            next_action="fix_request",
        )
    capture = selection.capture
    return {
        "capture": {
            "id": capture_id_wire(int(capture.id)),
            "kind": capture_kind,
            "final_url": capture.final_url_override or selection.original_url,
            "http_status": capture.http_status,
        },
        "frontier_children": [],
    }
