from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from webarchiver.artifact_identity import ARTIFACT_HASH_BYTES
from webarchiver.artifact_locator import artifact_id_wire
from webarchiver.api.deps import db_session, global_execution_scope
from webarchiver.application.archive_service import (
    ArchiveCommitOutcomeUnknown,
    ArchiveService,
)
from webarchiver.capture_identity import (
    CAPTURE_GENERATOR_SLOT,
    capture_duration,
    capture_finished_at,
    capture_id_wire,
    capture_second_boundary,
    unpack_capture_id,
)
from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
)
from webarchiver.route_packages.routing import GlobalExecutionScope
from webarchiver.replay.capture_lookup import (
    ReplayGraphError,
    ReplaySelection,
    capture_selections,
    get_url_rows,
)
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.settings import get_settings
from webarchiver.time import (
    PROJECT_EPOCH_UTC,
    PROJECT_SECOND_HORIZON_UTC,
    PROJECT_SECOND_MAX,
    unix_seconds,
)
from webarchiver.url_identity import (
    canonical_wire_url,
    path_digest,
    persisted_url_identity,
    reconstruct_persisted_url,
    replay_url,
)


router = APIRouter(prefix="/api/archive", tags=["archive"])
_PROJECT_EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)
_PROJECT_HORIZON_UNIX_SECOND = unix_seconds(PROJECT_SECOND_HORIZON_UTC)
_CAPTURE_GRAPH_UNAVAILABLE = "archive capture graph unavailable"
_COMMIT_INDETERMINATE_MESSAGE = "reconcile original candidate; do not resubmit"
_COMMIT_INDETERMINATE_OPENAPI: dict[str, Any] = {
    "description": (
        "PostgreSQL did not acknowledge COMMIT. Reconcile the returned original "
        "candidate and do not resubmit the archive request."
    ),
    "content": {
        "application/json": {
            "schema": {
                "type": "object",
                "required": [
                    "status",
                    "capture_kind",
                    "capture_id",
                    "url",
                    "next_action",
                ],
                "properties": {
                    "status": {"type": "string", "const": "commit_indeterminate"},
                    "capture_kind": {
                        "type": "string",
                        "enum": ["get", "post"],
                    },
                    "capture_id": {
                        "type": "string",
                        "pattern": "^(?:0|[1-9][0-9]*)$",
                    },
                    "url": {"type": "string", "format": "uri"},
                    "next_action": {
                        "type": "string",
                        "const": _COMMIT_INDETERMINATE_MESSAGE,
                    },
                },
            }
        }
    },
}


@dataclass(frozen=True, slots=True)
class _UrlIdentityCandidate:
    kind: str
    url_id: int
    original_url: str
    capture_id: int


def runtime_archive_service(request: Request) -> ArchiveService:
    """Resolve the one application facade owned by the production runtime."""

    try:
        return request.app.state.site_ai_runtime.require_archive_service()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="execution boundary unavailable",
        ) from exc


def archive_commit_outcome_unknown_response(
    _request: Request,
    exc: ArchiveCommitOutcomeUnknown,
) -> JSONResponse:
    """Expose the original candidate without turning uncertainty into a retry."""

    receipt = exc.receipt
    return JSONResponse(
        status_code=202,
        content={
            "status": "commit_indeterminate",
            "capture_kind": receipt.intent.capture_kind,
            "capture_id": capture_id_wire(receipt.result.capture_id),
            "url": receipt.expected_url,
            "next_action": _COMMIT_INDETERMINATE_MESSAGE,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/captures",
    status_code=201,
    responses={202: _COMMIT_INDETERMINATE_OPENAPI},
)
def create_archive_capture(
    payload: dict[str, object],
    db: Session = Depends(db_session),
    execution_scope: GlobalExecutionScope = Depends(global_execution_scope),
    service: ArchiveService = Depends(runtime_archive_service),
) -> dict[str, object]:
    url = payload.get("url")
    method = payload.get("method", "get")
    body = payload.get("body", "")
    content_type = payload.get("content_type")
    proxy_url = payload.get("proxy_url")
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(status_code=400, detail="url is required")
    if not isinstance(method, str):
        raise HTTPException(status_code=400, detail="method must be get or post")
    if not isinstance(body, (str, bytes)):
        raise HTTPException(status_code=400, detail="body must be text or bytes")
    if content_type is not None and not isinstance(content_type, str):
        raise HTTPException(status_code=400, detail="content_type must be a string")
    if proxy_url is not None and not isinstance(proxy_url, str):
        raise HTTPException(status_code=400, detail="proxy_url must be a string")
    result = service.capture_url(
        db,
        url.strip(),
        proxy_url=(
            proxy_url.strip()
            if isinstance(proxy_url, str) and proxy_url.strip()
            else None
        ),
        request_method=method,
        request_body=body,
        request_content_type=content_type,
        execution_scope=execution_scope,
    )
    response = dict(result)
    response.pop("url", None)
    response["capture_id"] = capture_id_wire(response["capture_id"])
    for key in (
        "artifact_id",
        "request_artifact_id",
        "response_artifact_id",
    ):
        artifact_id = response.get(key)
        if artifact_id is not None:
            response[key] = artifact_id_wire(artifact_id)
    response["finished_at"] = unix_seconds(response["finished_at"])
    return response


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
        raise HTTPException(status_code=400, detail="capture_kind must be all, get, or post")
    positions = _decode_cursor(cursor) if cursor else {"get": 0, "post": 0}
    candidates: list[_UrlIdentityCandidate] = []
    if capture_kind in {"all", "get"}:
        candidates.extend(
            _url_identity_candidates(
                db,
                kind="get",
                url_model=GetUrl,
                capture_model=GetCapture,
                after_id=int(positions.get("get", 0)),
                search=q.strip(),
                http_status=http_status,
                from_second=from_second,
                to_second=to_second,
                limit=limit,
            )
        )
    if capture_kind in {"all", "post"}:
        candidates.extend(
            _url_identity_candidates(
                db,
                kind="post",
                url_model=PostUrl,
                capture_model=PostCapture,
                after_id=int(positions.get("post", 0)),
                search=q.strip(),
                http_status=http_status,
                from_second=from_second,
                to_second=to_second,
                limit=limit,
            )
        )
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
        "next_cursor": _encode_cursor(next_positions) if len(candidates) > limit else None,
    }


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
        raise HTTPException(status_code=400, detail="capture_kind must be all, get, or post")
    original_url = canonical_wire_url(url)
    get_urls = get_url_rows(db, original_url)
    post_urls = _post_urls_for_identity(db, original_url)
    if not get_urls and not post_urls:
        raise HTTPException(status_code=404, detail="archived URL identity not found")
    cursor_key = _history_cursor_key(_decode_cursor(cursor)) if cursor else None
    items: list[dict[str, object]] = []
    if get_urls and capture_kind in {"all", "get"}:
        url_ids = {int(row.id) for row in get_urls}
        capture_ids = _history_capture_ids(
            db,
            model=GetCapture,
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
        capture_ids = _history_capture_ids(
            db,
            model=PostCapture,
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
            _encode_cursor(_history_cursor(page[-1]))
            if len(items) > limit and page
            else None
        ),
        "timemap_url": f"/api/replay/timemap?url={_query_quote(original_url)}",
    }


def _post_urls_for_identity(db: Session, url: str) -> tuple[PostUrl, ...]:
    scheme, _hostname, path = persisted_url_identity(url)
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return ()
    rows = (
        db.query(PostUrl)
        .join(FullDomain, FullDomain.id == PostUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(
            ApexDomain.apex_hostname == apex,
            FullDomain.subdomain == subdomain,
            PostUrl.is_https.is_(scheme == "https"),
            PostUrl.path_digest == path_digest(path),
            PostUrl.path == path,
        )
        .all()
    )
    return tuple(rows)


def _url_identity_candidates(
    db: Session,
    *,
    kind: str,
    url_model: type[GetUrl] | type[PostUrl],
    capture_model: type[GetCapture] | type[PostCapture],
    after_id: int,
    search: str,
    http_status: int | None,
    from_second: int | None,
    to_second: int | None,
    limit: int,
) -> list[_UrlIdentityCandidate]:
    statement = _url_identity_candidate_statement(
        kind=kind,
        url_model=url_model,
        capture_model=capture_model,
        after_id=after_id,
        search=search,
        http_status=http_status,
        from_second=from_second,
        to_second=to_second,
        limit=limit,
    )
    rows = db.execute(statement).all()
    try:
        return [
            _UrlIdentityCandidate(
                kind=kind,
                url_id=url_id,
                original_url=reconstruct_persisted_url(
                    apex_hostname=apex_hostname,
                    subdomain=subdomain,
                    is_https=is_https,
                    path=path,
                ),
                capture_id=capture_id,
            )
            for (
                url_id,
                is_https,
                path,
                subdomain,
                apex_hostname,
                capture_id,
            ) in rows
        ]
    except (TypeError, ValueError, OverflowError) as exc:
        raise _capture_graph_http_error(exc) from exc


def _url_identity_candidate_statement(
    *,
    kind: str,
    url_model: type[GetUrl] | type[PostUrl],
    capture_model: type[GetCapture] | type[PostCapture],
    after_id: int,
    search: str,
    http_status: int | None,
    from_second: int | None,
    to_second: int | None,
    limit: int,
):
    capture_predicates = [capture_model.url_id == url_model.id]
    capture_filter = _capture_filter(
        capture_model,
        http_status,
        from_second,
        to_second,
    )
    if capture_filter is not None:
        capture_predicates.append(capture_filter)
    latest_capture = (
        sa.select(capture_model.id.label("capture_id"))
        .where(*capture_predicates)
        .order_by(capture_model.id.desc())
        .limit(1)
        .correlate(url_model)
        .lateral(f"archive_{kind}_capture_candidate")
    )
    statement = (
        sa.select(
            url_model.id.label("url_id"),
            url_model.is_https,
            url_model.path,
            FullDomain.subdomain,
            ApexDomain.apex_hostname,
            latest_capture.c.capture_id,
        )
        .select_from(url_model)
        .join(FullDomain, FullDomain.id == url_model.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .join(latest_capture, sa.true())
        .where(url_model.id > after_id)
    )
    if search:
        statement = statement.where(_url_component_search(url_model, search))
    return statement.order_by(url_model.id.asc()).limit(limit + 1)


def _url_component_search(model: type[GetUrl] | type[PostUrl], value: str):
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    return sa.or_(
        ApexDomain.apex_hostname.ilike(pattern, escape="\\"),
        FullDomain.subdomain.ilike(pattern, escape="\\"),
        model.path.ilike(pattern, escape="\\"),
    )


def _url_identity_item(
    candidate: _UrlIdentityCandidate,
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
            "response_artifact_id": artifact_id_wire(
                int(row.response_artifact_id)
            ),
            "request_artifact_id": artifact_id_wire(
                int(row.request_artifact_id)
            ),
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
        raise _capture_graph_http_error(exc) from exc


def _history_capture_ids(
    db: Session,
    *,
    model: type[GetCapture] | type[PostCapture],
    url_ids: set[int],
    kind_order: int,
    http_status: int | None,
    from_second: int | None,
    to_second: int | None,
    before: tuple[int, int, int] | None,
    limit: int,
) -> list[int]:
    query = db.query(model.id).filter(model.url_id.in_(url_ids))
    time_filter = _capture_filter(model, http_status, from_second, to_second)
    if time_filter is not None:
        query = query.filter(time_filter)
    cursor_filter = _capture_cursor_filter(model, kind_order=kind_order, before=before)
    if cursor_filter is not None:
        query = query.filter(cursor_filter)
    return [
        row.id
        for row in query.order_by(model.id.desc()).limit(limit + 1).all()
    ]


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
            _validate_archive_selection(
                selection,
                kind=kind,
                capture_id=capture_id,
                url_ids=url_ids,
                original_url=original_url,
            )
        return selections
    except (ReplayGraphError, TypeError, ValueError, OverflowError) as exc:
        raise _capture_graph_http_error(exc) from exc


def _verified_url_candidate_selections(
    db: Session,
    candidates: list[_UrlIdentityCandidate],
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
                capture_id = _integer_id(candidate.capture_id, "Capture id")
                _validate_archive_selection(
                    selection,
                    kind=kind,
                    capture_id=capture_id,
                    url_ids={_integer_id(candidate.url_id, "URL id")},
                    original_url=candidate.original_url,
                )
                key = kind, capture_id
                if key in verified:
                    raise ReplayGraphError("duplicate archive Capture candidate")
                verified[key] = selection
        return verified
    except (ReplayGraphError, TypeError, ValueError, OverflowError) as exc:
        raise _capture_graph_http_error(exc) from exc


def _validate_archive_selection(
    selection: ReplaySelection,
    *,
    kind: str,
    capture_id: int,
    url_ids: set[int],
    original_url: str,
) -> None:
    if not isinstance(selection, ReplaySelection) or selection.kind != kind:
        raise ReplayGraphError("Capture verifier returned the wrong kind")
    if (
        selection.artifact is None
        or not isinstance(selection.response_content_type, str)
        or not selection.response_content_type.strip()
    ):
        raise ReplayGraphError("Capture response graph is incomplete")
    if kind == "get":
        if not isinstance(selection.capture, GetCapture) or not isinstance(
            selection.url,
            GetUrl,
        ):
            raise ReplayGraphError("GET Capture verifier returned the wrong graph")
    elif kind == "post":
        if not isinstance(selection.capture, PostCapture) or not isinstance(
            selection.url,
            PostUrl,
        ):
            raise ReplayGraphError("POST Capture verifier returned the wrong graph")
        if (
            selection.request_artifact is None
            or not isinstance(selection.request_content_type, str)
            or not selection.request_content_type.strip()
        ):
            raise ReplayGraphError("POST request graph is incomplete")
    else:
        raise ReplayGraphError("Capture verifier returned an unsupported kind")

    actual_capture_id = _integer_id(selection.capture.id, "Capture id")
    parts = unpack_capture_id(actual_capture_id)
    if parts.generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ReplayGraphError("Capture uses an unsupported generator slot")
    if actual_capture_id != capture_id:
        raise ReplayGraphError("Capture verifier returned a different identity")
    capture_url_id = _integer_id(selection.capture.url_id, "Capture URL id")
    selection_url_id = _integer_id(selection.url.id, "URL id")
    if capture_url_id != selection_url_id or selection_url_id not in url_ids:
        raise ReplayGraphError("Capture belongs to a different URL identity")
    if selection.original_url != original_url:
        raise ReplayGraphError("Capture belongs to a different URL identity")


def _integer_id(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReplayGraphError(f"{label} must be an integer")
    return value


def _capture_graph_http_error(_exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=_CAPTURE_GRAPH_UNAVAILABLE)


def _capture_cursor_filter(
    model: type[GetCapture] | type[PostCapture],
    *,
    kind_order: int,
    before: tuple[int, int, int] | None,
):
    if before is None:
        return None
    cursor_second, cursor_kind, cursor_id = before
    if cursor_second < _PROJECT_EPOCH_UNIX_SECOND:
        return sa.false()
    if cursor_second > _PROJECT_HORIZON_UNIX_SECOND:
        return None
    project_second = cursor_second - _PROJECT_EPOCH_UNIX_SECOND
    if kind_order == cursor_kind:
        return model.id < cursor_id
    boundary = capture_second_boundary(project_second)
    if kind_order > cursor_kind:
        return model.id < boundary
    if project_second == PROJECT_SECOND_MAX:
        return None
    return model.id < capture_second_boundary(project_second + 1)


def _capture_filter(model, status: int | None, start: int | None, end: int | None):
    conditions = []
    if status is not None:
        conditions.append(model.http_status == status)
    if start is not None:
        if start > _PROJECT_HORIZON_UNIX_SECOND:
            return sa.false()
        if start >= _PROJECT_EPOCH_UNIX_SECOND:
            conditions.append(
                model.id >= capture_second_boundary(start - _PROJECT_EPOCH_UNIX_SECOND)
            )
    if end is not None:
        if end < _PROJECT_EPOCH_UNIX_SECOND:
            return sa.false()
        if end < _PROJECT_HORIZON_UNIX_SECOND:
            conditions.append(
                model.id < capture_second_boundary(end - _PROJECT_EPOCH_UNIX_SECOND + 1)
            )
    if not conditions:
        return None
    return sa.and_(*conditions)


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


def _encode_cursor(payload: dict[str, object]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(value: str) -> dict[str, object]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid cursor")
    return payload


def _query_quote(value: str) -> str:
    return quote(value, safe="")


def _content_hash_hex(value: object) -> str:
    if (
        isinstance(value, (bytes, bytearray, memoryview))
        and len(value) == ARTIFACT_HASH_BYTES
    ):
        return bytes(value).hex()
    raise TypeError(
        f"Artifact content_hash must be {ARTIFACT_HASH_BYTES}-byte binary data"
    )
