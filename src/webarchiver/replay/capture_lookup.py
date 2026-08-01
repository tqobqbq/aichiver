from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime

import xxhash
from sqlalchemy.orm import Session

from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    RequestBody,
    SchemeCode,
)
from webarchiver.url_identity import equivalent_persisted_urls
from webarchiver.request_identity import NormalizedRequestIdentity
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.shared import exact_persisted_url_identity, find_exact_get_url_by_identity
from webarchiver.time import unix_seconds


class ReplayStorageError(RuntimeError):
    """An archived identity exists but its immutable payload is unavailable."""


@dataclass(frozen=True, slots=True)
class ReplaySelection:
    kind: str
    capture: GetCapture | PostCapture
    artifact: Artifact
    original_url: str
    capture_second: int
    candidate_count: int


def get_url_rows(db: Session, url: str) -> tuple[GetUrl, ...]:
    rows: dict[int, GetUrl] = {}
    for candidate in equivalent_persisted_urls(url):
        row = find_exact_get_url_by_identity(db, candidate)
        if row is not None:
            rows[int(row.id)] = row
    return tuple(rows.values())


def post_url_rows(db: Session, url: str, content_type: str) -> tuple[PostUrl, ...]:
    rows: dict[int, PostUrl] = {}
    for candidate in equivalent_persisted_urls(url):
        row = _find_post_url_by_identity(db, candidate, content_type)
        if row is not None:
            rows[int(row.id)] = row
    return tuple(rows.values())


def get_capture_records(db: Session, url: str) -> list[ReplaySelection]:
    url_rows = get_url_rows(db, url)
    if not url_rows:
        return []
    ids = [int(row.id) for row in url_rows]
    original_by_id = {int(row.id): str(row.original_url) for row in url_rows}
    rows = (
        db.query(GetCapture, Artifact)
        .join(Artifact, Artifact.id == GetCapture.artifact_id)
        .filter(
            GetCapture.url_id.in_(ids),
            GetCapture.status == CaptureStatus.COMPLETED,
            GetCapture.finished_at.is_not(None),
            GetCapture.is_deleted.is_(False),
            Artifact.is_deleted.is_(False),
        )
        .all()
    )
    count = len(rows)
    return [
        ReplaySelection(
            kind="get",
            capture=capture,
            artifact=artifact,
            original_url=original_by_id[int(capture.url_id)],
            capture_second=capture_second(capture.finished_at),
            candidate_count=count,
        )
        for capture, artifact in rows
    ]


def nearest_get_capture(db: Session, url: str, target_second: int | None) -> ReplaySelection | None:
    return select_nearest_capture(get_capture_records(db, url), target_second)


def nearest_post_capture(
    db: Session,
    url: str,
    request: NormalizedRequestIdentity,
    target_second: int,
) -> ReplaySelection | None:
    url_rows = post_url_rows(db, url, request.content_type)
    if not url_rows:
        return None
    request_artifact = _exact_request_artifact(db, request.body)
    if request_artifact is None:
        return None
    url_ids = [int(row.id) for row in url_rows]
    original_by_id = {int(row.id): str(row.original_url) for row in url_rows}
    content_type_codes = {int(row.request_content_type_code) for row in url_rows}
    request_body_ids = [
        int(row.id)
        for row in db.query(RequestBody)
        .filter(
            RequestBody.artifact_id == request_artifact.id,
            RequestBody.request_content_type_code.in_(content_type_codes),
        )
        .all()
    ]
    if not request_body_ids:
        return None
    rows = (
        db.query(PostCapture, Artifact)
        .join(Artifact, Artifact.id == PostCapture.response_artifact_id)
        .filter(
            PostCapture.url_id.in_(url_ids),
            PostCapture.request_body_id.in_(request_body_ids),
            PostCapture.status == CaptureStatus.COMPLETED,
            PostCapture.finished_at.is_not(None),
            PostCapture.is_deleted.is_(False),
            Artifact.is_deleted.is_(False),
        )
        .all()
    )
    count = len(rows)
    candidates = [
        ReplaySelection(
            kind="post",
            capture=capture,
            artifact=artifact,
            original_url=original_by_id[int(capture.url_id)],
            capture_second=capture_second(capture.finished_at),
            candidate_count=count,
        )
        for capture, artifact in rows
    ]
    return select_nearest_capture(candidates, target_second)


def read_selection_bytes(selection: ReplaySelection) -> bytes:
    try:
        payload = build_artifact_storage().get_bytes(selection.artifact.storage_path)
    except Exception as exc:
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload is unavailable"
        ) from exc
    if not isinstance(payload, bytes) or len(payload) != int(selection.artifact.size_bytes):
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload is corrupt"
        )
    if xxhash.xxh3_128_hexdigest(payload) != str(selection.artifact.content_hash):
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload digest is invalid"
        )
    return payload


def response_content_type(db: Session, selection: ReplaySelection) -> str | None:
    code_id = selection.capture.content_type_code
    if code_id is None:
        return None
    row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    return str(row.name).strip() if row is not None and row.name else None


def response_status(selection: ReplaySelection) -> int:
    value = selection.capture.http_status
    return int(value) if isinstance(value, int) and 100 <= value <= 599 else 200


def capture_second(value: datetime) -> int:
    second = unix_seconds(value)
    if second is None:
        raise TypeError("capture timestamp must be a datetime")
    return second


def select_nearest_capture(
    candidates: list[ReplaySelection],
    target_second: int | None,
) -> ReplaySelection | None:
    if not candidates:
        return None
    if target_second is None:
        return max(candidates, key=lambda item: (item.capture_second, int(item.capture.id)))
    return min(
        candidates,
        key=lambda item: (
            abs(item.capture_second - target_second),
            item.capture_second,
            int(item.capture.id),
        ),
    )


def _exact_request_artifact(db: Session, body: bytes) -> Artifact | None:
    artifact = (
        db.query(Artifact)
        .filter(
            Artifact.size_bytes == len(body),
            Artifact.content_hash == xxhash.xxh3_128_hexdigest(body),
            Artifact.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if artifact is None:
        return None
    try:
        persisted = build_artifact_storage().get_bytes(artifact.storage_path)
    except Exception as exc:
        raise ReplayStorageError("archived POST request body is unavailable") from exc
    if (
        not isinstance(persisted, bytes)
        or len(persisted) != int(artifact.size_bytes)
        or xxhash.xxh3_128_hexdigest(persisted) != str(artifact.content_hash)
    ):
        raise ReplayStorageError("archived POST request body is corrupt")
    return artifact if persisted == body else None


def _find_post_url_by_identity(db: Session, url: str, content_type: str) -> PostUrl | None:
    scheme, _host, path = exact_persisted_url_identity(url)
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return None
    no_autoflush = getattr(db, "no_autoflush", nullcontext())
    with no_autoflush:
        apex_row = (
            db.query(ApexDomain)
            .filter(ApexDomain.apex_hostname == apex, ApexDomain.is_deleted.is_(False))
            .one_or_none()
        )
        if apex_row is None:
            return None
        domain = (
            db.query(FullDomain)
            .filter(
                FullDomain.apex_domain_id == apex_row.id,
                FullDomain.subdomain == subdomain,
                FullDomain.is_deleted.is_(False),
            )
            .one_or_none()
        )
        scheme_row = db.query(SchemeCode).filter(SchemeCode.name == scheme).one_or_none()
        content_type_row = db.query(ContentTypeCode).filter(ContentTypeCode.name == content_type).one_or_none()
        if domain is None or scheme_row is None or content_type_row is None:
            return None
        return (
            db.query(PostUrl)
            .filter(
                PostUrl.full_domain_id == domain.id,
                PostUrl.scheme_code == scheme_row.id,
                PostUrl.path == path,
                PostUrl.request_content_type_code == content_type_row.id,
                PostUrl.is_deleted.is_(False),
            )
            .one_or_none()
        )


__all__ = [
    "ReplaySelection",
    "ReplayStorageError",
    "capture_second",
    "get_capture_records",
    "get_url_rows",
    "nearest_get_capture",
    "nearest_post_capture",
    "post_url_rows",
    "read_selection_bytes",
    "response_content_type",
    "response_status",
    "select_nearest_capture",
]
