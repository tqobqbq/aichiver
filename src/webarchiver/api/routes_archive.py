from __future__ import annotations

import base64
from datetime import datetime, timezone
import json

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.models import (
    Artifact,
    ContentTypeCode,
    CrawlerScript,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    RequestBody,
)
from webarchiver.replay.capture_lookup import get_url_rows
from webarchiver.url_identity import equivalent_persisted_urls, replay_url
from webarchiver.settings import get_settings
from webarchiver.time import unix_seconds


router = APIRouter(prefix="/api/archive", tags=["archive"])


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
        .filter(PostUrl.original_url.in_(equivalent_persisted_urls(url)), PostUrl.is_deleted.is_(False))
        .all()
    )
    if not get_urls and not post_urls:
        raise HTTPException(status_code=404, detail="archived URL identity not found")
    items: list[dict[str, object]] = []
    if get_urls and capture_kind in {"all", "get"}:
        rows = (
            db.query(GetCapture)
            .filter(GetCapture.url_id.in_([row.id for row in get_urls]), GetCapture.is_deleted.is_(False))
            .all()
        )
        items.extend(_get_item(row) for row in rows if _matches(row, http_status, from_second, to_second))
    if post_urls and capture_kind in {"all", "post"}:
        rows = (
            db.query(PostCapture)
            .filter(PostCapture.url_id.in_([row.id for row in post_urls]), PostCapture.is_deleted.is_(False))
            .all()
        )
        request_bodies = {
            row.id: row
            for row in db.query(RequestBody).filter(RequestBody.id.in_([item.request_body_id for item in rows])).all()
        } if rows else {}
        artifact_ids = [body.artifact_id for body in request_bodies.values()]
        artifacts = {
            row.id: row for row in db.query(Artifact).filter(Artifact.id.in_(artifact_ids)).all()
        } if artifact_ids else {}
        content_type_ids = {body.request_content_type_code for body in request_bodies.values()}
        content_types = {
            row.id: row.name
            for row in db.query(ContentTypeCode).filter(ContentTypeCode.id.in_(content_type_ids)).all()
        } if content_type_ids else {}
        items.extend(
            _post_item(row, request_bodies, artifacts, content_types)
            for row in rows
            if _matches(row, http_status, from_second, to_second)
        )
    script_ids = {int(item["script_id"]) for item in items if item.get("script_id") is not None}
    script_paths = {
        row.id: row.script_path for row in db.query(CrawlerScript).filter(CrawlerScript.id.in_(script_ids)).all()
    } if script_ids else {}
    for item in items:
        item["script_path"] = script_paths.get(item.get("script_id"))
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


def _get_item(row: GetCapture) -> dict[str, object]:
    return {
        "kind": "get",
        "id": row.id,
        "url_id": row.url_id,
        "status": row.status.value,
        "http_status": row.http_status,
        "final_url": row.final_url,
        "started_at": unix_seconds(row.started_at),
        "finished_at": unix_seconds(row.finished_at),
        "script_id": row.script_id,
        "artifact_id": row.artifact_id,
        "artifact_available": row.artifact_id is not None,
        "content_type_code": row.content_type_code,
    }


def _post_item(row: PostCapture, bodies: dict, artifacts: dict, content_types: dict) -> dict[str, object]:
    body = bodies.get(row.request_body_id)
    artifact = artifacts.get(body.artifact_id) if body is not None else None
    return {
        "kind": "post",
        "id": row.id,
        "url_id": row.url_id,
        "status": row.status.value,
        "http_status": row.http_status,
        "final_url": row.final_url,
        "started_at": unix_seconds(row.started_at),
        "finished_at": unix_seconds(row.finished_at),
        "script_id": row.script_id,
        "response_artifact_id": row.response_artifact_id,
        "artifact_available": row.response_artifact_id is not None,
        "request_body_id": row.request_body_id,
        "request_content_type": content_types.get(body.request_content_type_code) if body is not None else None,
        "request_body_digest": artifact.content_hash if artifact is not None else None,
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
