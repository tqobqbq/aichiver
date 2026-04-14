from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from webarchiver.capture.base import CaptureResult
from webarchiver.codebooks import content_type_codes, request_method_codes, scheme_codes
from webarchiver.db.enums import CaptureStatus, DdlMode, FrontierStatus, ScriptStatus, TriggerType
from webarchiver.db.models import (
    ApexDomain,
    CrawlerScript,
    CrawlFrontier,
    FullDomain,
    GetArtifact,
    GetCapture,
    PostArtifact,
    PostCapture,
    ScriptTrial,
    Url,
)
from webarchiver.domains import extract_domain_parts
from webarchiver.storage.factory import build_artifact_storage


@dataclass(slots=True)
class PersistedScriptCapture:
    capture_id: int
    capture_kind: str
    script_id: int
    request_artifact_id: int | None = None
    response_artifact_id: int | None = None


def _hash_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _path_with_query(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        return f"{path}?{parts.query}"
    return path


def get_or_create_apex_domain(db: Session, workspace_id: int, url: str) -> ApexDomain | None:
    apex, _subdomain = extract_domain_parts(url)
    if not apex:
        return None
    row = db.query(ApexDomain).filter(ApexDomain.workspace_id == workspace_id, ApexDomain.apex_hostname == apex).one_or_none()
    if row is None:
        row = ApexDomain(workspace_id=workspace_id, apex_hostname=apex)
        db.add(row)
        db.flush()
    scheme = (urlsplit(url).scheme or "").lower()
    if scheme == "http":
        row.seen_http = True
    if scheme == "https":
        row.seen_https = True
    return row


def get_or_create_full_domain(db: Session, workspace_id: int, url: str) -> FullDomain | None:
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return None
    apex_row = get_or_create_apex_domain(db, workspace_id=workspace_id, url=url)
    row = (
        db.query(FullDomain)
        .filter(
            FullDomain.workspace_id == workspace_id,
            FullDomain.apex_domain_id == apex_row.id,
            FullDomain.subdomain == subdomain,
        )
        .one_or_none()
    )
    if row is None:
        row = FullDomain(workspace_id=workspace_id, apex_domain_id=apex_row.id, subdomain=subdomain)
        db.add(row)
        db.flush()
    return row


def get_or_create_url(
    db: Session,
    *,
    workspace_id: int,
    url: str,
    method_name: str,
) -> Url:
    full_domain = get_or_create_full_domain(db, workspace_id=workspace_id, url=url)
    scheme_code = scheme_codes.get_or_create(db, urlsplit(url).scheme or "https")
    method_code = request_method_codes.get_or_create(db, method_name)
    path = _path_with_query(url)
    existing = (
        db.query(Url)
        .filter(
            Url.full_domain_id == full_domain.id,
            Url.scheme_code == scheme_code,
            Url.method_code == method_code,
            Url.path == path,
        )
        .one_or_none()
    )
    if existing:
        existing.last_seen_at = datetime.now(UTC)
        return existing
    row = Url(
        workspace_id=workspace_id,
        full_domain_id=full_domain.id,
        scheme_code=scheme_code,
        method_code=method_code,
        path=path,
        original_url=url,
        first_seen_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return row


def get_or_create_get_artifact(db: Session, workspace_id: int, data: bytes, content_type: str | None) -> GetArtifact:
    content_hash = _hash_bytes(data)
    size_bytes = len(data)
    existing = (
        db.query(GetArtifact)
        .filter(
            GetArtifact.workspace_id == workspace_id,
            GetArtifact.content_hash == content_hash,
            GetArtifact.size_bytes == size_bytes,
            GetArtifact.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if existing:
        return existing
    storage = build_artifact_storage()
    suffix = ".html" if content_type and "html" in content_type.lower() else ".bin"
    key = f"get-artifacts/{workspace_id}/{content_hash[:2]}/{content_hash}{suffix}"
    stored = storage.put_bytes(key, data, content_type=content_type)
    row = GetArtifact(
        workspace_id=workspace_id,
        storage_path=stored.storage_key,
        content_hash=stored.content_hash or content_hash,
        size_bytes=stored.size_bytes or size_bytes,
        content_type_code=content_type_codes.get_or_create(db, content_type or "application/octet-stream"),
    )
    db.add(row)
    db.flush()
    return row


def get_or_create_post_artifact(db: Session, workspace_id: int, data: bytes, content_type: str | None) -> PostArtifact:
    content_hash = _hash_bytes(data)
    size_bytes = len(data)
    existing = (
        db.query(PostArtifact)
        .filter(
            PostArtifact.workspace_id == workspace_id,
            PostArtifact.content_hash == content_hash,
            PostArtifact.size_bytes == size_bytes,
            PostArtifact.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if existing:
        return existing
    storage = build_artifact_storage()
    key = f"post-artifacts/{workspace_id}/{content_hash[:2]}/{content_hash}.bin"
    stored = storage.put_bytes(key, data, content_type=content_type)
    row = PostArtifact(
        workspace_id=workspace_id,
        storage_path=stored.storage_key,
        content_hash=stored.content_hash or content_hash,
        size_bytes=stored.size_bytes or size_bytes,
        content_type_code=content_type_codes.get_or_create(db, content_type or "application/octet-stream"),
    )
    db.add(row)
    db.flush()
    return row


def get_script_by_path(db: Session, script_path: str) -> CrawlerScript:
    row = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
    if row is None:
        raise RuntimeError(f"Script not registered: {script_path}")
    return row


def persist_script_capture(
    db: Session,
    *,
    workspace_id: int,
    url: str,
    script_path: str,
    capture_result: CaptureResult,
    analysis_payload: dict,
    request_body: bytes | None = None,
    request_content_type: str | None = None,
) -> PersistedScriptCapture:
    script_row = get_script_by_path(db, script_path)
    method_name = "post" if request_body is not None else "get"
    url_row = get_or_create_url(db, workspace_id=workspace_id, url=url, method_name=method_name)
    response_bytes = capture_result.raw_bytes or (capture_result.html or capture_result.text_content or "").encode("utf-8")
    response_artifact = get_or_create_get_artifact(db, workspace_id=workspace_id, data=response_bytes, content_type=capture_result.content_type)

    now = datetime.now(UTC)
    validation_report = analysis_payload.get("validation_report") or {}
    self_validation_passed = bool(validation_report) or bool(analysis_payload.get("title") or analysis_payload.get("text"))

    if request_body is None:
        capture = GetCapture(
            workspace_id=workspace_id,
            url_id=url_row.id,
            script_id=script_row.id,
            artifact_id=response_artifact.id,
            trigger_type=TriggerType.SEED,
            status=CaptureStatus.COMPLETED,
            http_status=capture_result.status_code,
            content_type_code=response_artifact.content_type_code,
            response_headers_json=capture_result.metadata.get("headers") if isinstance(capture_result.metadata, dict) else None,
            final_url=capture_result.final_url,
            started_at=now,
            finished_at=now,
        )
        db.add(capture)
        db.flush()
        capture_id = capture.id
        capture_kind = "get"
        request_artifact_id = None
        response_artifact_id = response_artifact.id
    else:
        request_artifact = get_or_create_post_artifact(
            db,
            workspace_id=workspace_id,
            data=request_body,
            content_type=request_content_type,
        )
        capture = PostCapture(
            workspace_id=workspace_id,
            url_id=url_row.id,
            script_id=script_row.id,
            request_artifact_id=request_artifact.id,
            response_artifact_id=response_artifact.id,
            trigger_type=TriggerType.SEED,
            status=CaptureStatus.COMPLETED,
            http_status=capture_result.status_code,
            content_type_code=response_artifact.content_type_code,
            response_headers_json=capture_result.metadata.get("headers") if isinstance(capture_result.metadata, dict) else None,
            final_url=capture_result.final_url,
            started_at=now,
            finished_at=now,
        )
        db.add(capture)
        db.flush()
        capture_id = capture.id
        capture_kind = "post"
        request_artifact_id = request_artifact.id
        response_artifact_id = response_artifact.id

    for candidate in (analysis_payload.get("new_urls") or [])[:200]:
        candidate_url = (candidate.get("url") or "").strip()
        if not candidate_url:
            continue
        candidate_row = get_or_create_url(db, workspace_id=workspace_id, url=candidate_url, method_name=candidate.get("method_hint") or "get")
        db.add(
            CrawlFrontier(
                workspace_id=workspace_id,
                url_id=candidate_row.id,
                source_capture_kind=capture_kind,
                source_capture_id=capture_id,
                depth=1,
                suggested_priority=int(candidate.get("suggested_priority") or 0),
                reason=candidate.get("reason"),
                should_render=bool(candidate.get("should_render")),
                status=FrontierStatus.QUEUED,
            )
        )

    db.add(
        ScriptTrial(
            script_id=script_row.id,
            capture_kind=capture_kind,
            capture_id=capture_id,
            ddl_mode=DdlMode.SIMULATE,
            success=True,
            self_validation_passed=self_validation_passed,
            validation_report_json=validation_report,
        )
    )

    apex_row = db.query(ApexDomain).filter(ApexDomain.id == url_row.full_domain_id).one_or_none()
    if apex_row is not None:
        apex_row.crawl_count += 1
        if capture_result.status_code and 200 <= capture_result.status_code < 400:
            apex_row.success_count += 1
        else:
            apex_row.failure_count += 1

    db.commit()
    return PersistedScriptCapture(
        capture_id=capture_id,
        capture_kind=capture_kind,
        script_id=script_row.id,
        request_artifact_id=request_artifact_id,
        response_artifact_id=response_artifact_id,
    )
