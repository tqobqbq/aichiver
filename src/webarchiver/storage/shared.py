from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlsplit

import xxhash

from webarchiver.db.codebooks import request_method_codes, scheme_codes
from webarchiver.db.models import Artifact, ApexDomain, FullDomain, Url
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.storage.factory import build_artifact_storage


def path_with_query(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        return f"{path}?{parts.query}"
    return path


def get_or_create_apex_domain(db, url: str) -> ApexDomain | None:
    apex, _subdomain = extract_domain_parts(url)
    if not apex:
        return None
    row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
    if row is None:
        row = ApexDomain(apex_hostname=apex)
        db.add(row)
        db.flush()
    scheme = (urlsplit(url).scheme or "").lower()
    if scheme == "http":
        row.seen_http = True
    if scheme == "https":
        row.seen_https = True
    return row


def get_or_create_full_domain(db, url: str) -> FullDomain | None:
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return None
    apex_row = get_or_create_apex_domain(db, url=url)
    row = (
        db.query(FullDomain)
        .filter(
            FullDomain.apex_domain_id == apex_row.id,
            FullDomain.subdomain == subdomain,
        )
        .one_or_none()
    )
    if row is None:
        row = FullDomain(apex_domain_id=apex_row.id, subdomain=subdomain)
        db.add(row)
        db.flush()
    return row


def get_or_create_url(db, url: str, method_name: str = "get") -> Url:
    full_domain = get_or_create_full_domain(db, url=url)
    scheme_code = scheme_codes.get_or_create(db, urlsplit(url).scheme or "https")
    method_code = request_method_codes.get_or_create(db, method_name)
    path = path_with_query(url)
    row = (
        db.query(Url)
        .filter(
            Url.full_domain_id == full_domain.id,
            Url.scheme_code == scheme_code,
            Url.method_code == method_code,
            Url.path == path,
        )
        .one_or_none()
    )
    if row is None:
        row = Url(
            full_domain_id=full_domain.id,
            scheme_code=scheme_code,
            method_code=method_code,
            path=path,
            original_url=url,
        )
        db.add(row)
        db.flush()
    return row


def ingest_discovered_url(db, url: str, method_name: str = "get") -> Url:
    row = get_or_create_url(db, url, method_name)
    now = datetime.now(UTC)
    if row.first_seen_at is None:
        row.first_seen_at = now
    row.last_seen_at = now
    return row


def store_artifact(db, data: bytes, content_type: str | None) -> Artifact:
    return _store_content_addressed_artifact(db, data=data, content_type=content_type)


def content_addressed_artifact_key(*, namespace: str, content_hash: str, content_type: str | None) -> str:
    normalized_hash = str(content_hash).strip().lower()
    if len(normalized_hash) != 32 or any(char not in "0123456789abcdef" for char in normalized_hash):
        raise ValueError("content_hash must be an xxh3-128 hex digest")
    normalized_namespace = namespace.strip().strip("/")
    if normalized_namespace != "artifacts":
        raise ValueError("unsupported artifact namespace")
    _ = content_type
    return f"{normalized_namespace}/{normalized_hash[:2]}/{normalized_hash}.bin"


def _store_content_addressed_artifact(db, *, data: bytes, content_type: str | None):
    _ = content_type
    content_hash = xxhash.xxh3_128_hexdigest(data)
    size_bytes = len(data)
    existing = (
        db.query(Artifact)
        .filter(
            Artifact.content_hash == content_hash,
            Artifact.size_bytes == size_bytes,
            Artifact.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if existing:
        return existing
    storage = build_artifact_storage()
    stored = storage.put_bytes(data, db=db, content_hash=content_hash, content_type=content_type)
    row = Artifact(
        file_id=int(getattr(stored, "file_id")),
        offset=int(getattr(stored, "offset")),
        content_hash=content_hash,
        size_bytes=size_bytes,
    )
    db.add(row)
    db.flush()
    return row


def _is_html_content_type(content_type: str | None) -> bool:
    return isinstance(content_type, str) and "html" in content_type.lower()
