from __future__ import annotations

import base64
from datetime import datetime, timezone
import json

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.artifact_identity import ARTIFACT_HASH_BYTES
from webarchiver.api.deps import db_session, global_execution_scope
from webarchiver.application.archive_capture import ArchiveCaptureRequest, ArchiveCaptureService
from webarchiver.capture.proxy_context import use_capture_proxy
from webarchiver.db.models import (
    Artifact,
    ContentTypeCode,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
)
from webarchiver.route_packages.routing import GlobalExecutionScope
from webarchiver.replay.capture_lookup import get_url_rows
from webarchiver.url_identity import canonical_wire_url, replay_url
from webarchiver.settings import get_settings
from webarchiver.time import unix_seconds


router = APIRouter(prefix="/api/archive", tags=["archive"])
archive_capture_service = ArchiveCaptureService()


@router.post("/captures", status_code=201)
def create_archive_capture(
    payload: dict[str, object],
    db: Session = Depends(db_session),
    execution_scope: GlobalExecutionScope = Depends(global_execution_scope),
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
    request = ArchiveCaptureRequest(
        url=url.strip(),
        method=method,
        body=body.encode("utf-8") if isinstance(body, str) else body,
        content_type=content_type,
    )
    try:
        with use_capture_proxy(proxy_url.strip() if isinstance(proxy_url, str) and proxy_url.strip() else None):
            result = archive_capture_service.capture(
                db,
                request,
                execution_scope=execution_scope,
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result.as_dict()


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
    candidates: list[dict[str, object]] = []
    if capture_kind in {"all", "get"}:
        query = db.query(GetUrl).filter(GetUrl.is_deleted.is_(False), GetUrl.id > int(positions.get("get", 0)))
        if q.strip():
            query = query.filter(GetUrl.original_url.ilike(f"%{q.strip()}%"))
        capture_filter = _capture_filter(GetCapture, http_status, from_second, to_second)
        if capture_filter is not None:
            query = query.filter(sa.exists().where(GetCapture.url_id == GetUrl.id).where(capture_filter))
        for row in query.order_by(GetUrl.id.asc()).limit(limit + 1).all():
            candidates.append({"kind": "get", "id": row.id, "url": row.original_url})
    if capture_kind in {"all", "post"}:
        query = db.query(PostUrl).filter(PostUrl.is_deleted.is_(False), PostUrl.id > int(positions.get("post", 0)))
        if q.strip():
            query = query.filter(PostUrl.original_url.ilike(f"%{q.strip()}%"))
        capture_filter = _capture_filter(PostCapture, http_status, from_second, to_second)
        if capture_filter is not None:
            query = query.filter(sa.exists().where(PostCapture.url_id == PostUrl.id).where(capture_filter))
        for row in query.order_by(PostUrl.id.asc()).limit(limit + 1).all():
            candidates.append(
                {
                    "kind": "post",
                    "id": row.id,
                    "url": row.original_url,
                    "request_content_type_code": row.request_content_type_code,
                }
            )
    candidates.sort(key=lambda item: (int(item["id"]), str(item["kind"])))
    page = candidates[:limit]
    next_positions = dict(positions)
    for item in page:
        next_positions[str(item["kind"])] = int(item["id"])
    return {
        "items": page,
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
    get_urls = get_url_rows(db, url)
    post_urls = (
        db.query(PostUrl)
        .filter(
            PostUrl.original_url == canonical_wire_url(url),
            PostUrl.is_deleted.is_(False),
        )
        .all()
    )
    if not get_urls and not post_urls:
        raise HTTPException(status_code=404, detail="archived URL identity not found")
    items: list[dict[str, object]] = []
    if get_urls and capture_kind in {"all", "get"}:
        get_url_by_id = {int(row.id): row for row in get_urls}
        rows = (
            db.query(GetCapture)
            .filter(GetCapture.url_id.in_([row.id for row in get_urls]), GetCapture.is_deleted.is_(False))
            .all()
        )
        items.extend(
            _get_item(row, get_url_by_id[int(row.url_id)])
            for row in rows
            if _matches(row, http_status, from_second, to_second)
        )
    if post_urls and capture_kind in {"all", "post"}:
        post_url_by_id = {int(row.id): row for row in post_urls}
        rows = (
            db.query(PostCapture)
            .filter(PostCapture.url_id.in_([row.id for row in post_urls]), PostCapture.is_deleted.is_(False))
            .all()
        )
        artifact_ids = [item.request_artifact_id for item in rows]
        artifacts = {
            row.id: row
            for row in db.query(Artifact)
            .filter(
                Artifact.id.in_(artifact_ids),
                Artifact.is_deleted.is_(False),
            )
            .all()
        } if artifact_ids else {}
        content_type_ids = {
            row.request_content_type_code for row in post_urls
        }
        content_types = {
            row.id: row.name
            for row in db.query(ContentTypeCode).filter(ContentTypeCode.id.in_(content_type_ids)).all()
        } if content_type_ids else {}
        items.extend(
            _post_item(
                row,
                post_url_by_id[int(row.url_id)],
                artifacts,
                content_types,
            )
            for row in rows
            if _matches(row, http_status, from_second, to_second)
        )
    for item in items:
        second = item.get("finished_at")
        item["replay_url"] = replay_url(get_settings().app_origin, int(second), url) if isinstance(second, int) else None
    items.sort(key=_history_key, reverse=True)
    if cursor:
        cursor_key = _history_cursor_key(_decode_cursor(cursor))
        items = [item for item in items if _history_key(item) < cursor_key]
    page = items[:limit]
    return {
        "url": url,
        "identities": {
            "get_url_ids": sorted(row.id for row in get_urls),
            "post_url_ids": sorted(row.id for row in post_urls),
        },
        "items": page,
        "has_more": len(items) > limit,
        "next_cursor": _encode_cursor(_history_cursor(page[-1])) if len(items) > limit and page else None,
        "timemap_url": f"/api/replay/timemap?url={_query_quote(url)}",
    }


def _get_item(row: GetCapture, url: GetUrl) -> dict[str, object]:
    return {
        "kind": "get",
        "id": row.id,
        "url_id": row.url_id,
        "http_status": row.http_status,
        "final_url": row.final_url_override or url.original_url,
        "started_at": unix_seconds(row.started_at),
        "finished_at": unix_seconds(row.finished_at),
        "artifact_id": row.artifact_id,
        "content_type_code": row.content_type_code,
    }


def _post_item(
    row: PostCapture,
    url: PostUrl,
    artifacts: dict,
    content_types: dict,
) -> dict[str, object]:
    artifact = artifacts.get(row.request_artifact_id)
    return {
        "kind": "post",
        "id": row.id,
        "url_id": row.url_id,
        "http_status": row.http_status,
        "final_url": row.final_url_override or url.original_url,
        "started_at": unix_seconds(row.started_at),
        "finished_at": unix_seconds(row.finished_at),
        "response_artifact_id": row.response_artifact_id,
        "request_artifact_id": row.request_artifact_id,
        "request_content_type": content_types.get(url.request_content_type_code),
        "request_body_digest": _content_hash_hex(artifact.content_hash) if artifact is not None else None,
        "request_body_size": artifact.size_bytes if artifact is not None else None,
        "content_type_code": row.content_type_code,
    }


def _matches(row, http_status: int | None, start: int | None, end: int | None) -> bool:
    second = unix_seconds(row.finished_at)
    return not (
        (http_status is not None and row.http_status != http_status)
        or (start is not None and (second is None or second < start))
        or (end is not None and (second is None or second > end))
    )


def _capture_filter(model, status: int | None, start: int | None, end: int | None):
    conditions = [model.is_deleted.is_(False)]
    if status is not None:
        conditions.append(model.http_status == status)
    if start is not None:
        conditions.append(model.finished_at >= datetime.fromtimestamp(start, tz=timezone.utc))
    if end is not None:
        conditions.append(model.finished_at <= datetime.fromtimestamp(end, tz=timezone.utc))
    return sa.and_(*conditions)


def _history_key(item: dict[str, object]) -> tuple[int, int, int]:
    return (int(item.get("finished_at") or -1), 1 if item["kind"] == "post" else 0, int(item["id"]))


def _history_cursor(item: dict[str, object]) -> dict[str, object]:
    second, kind, identifier = _history_key(item)
    return {"second": second, "kind": kind, "id": identifier}


def _history_cursor_key(payload: dict[str, object]) -> tuple[int, int, int]:
    try:
        return int(payload["second"]), int(payload["kind"]), int(payload["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid history cursor") from exc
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
    from urllib.parse import quote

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
