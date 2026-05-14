from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlsplit

from webarchiver.codebooks import content_type_codes, request_method_codes, scheme_codes
from webarchiver.db.models import ApexDomain, FullDomain, GetArtifact, PendingNetworkResponse, Url
from webarchiver.domains import extract_domain_parts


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


def store_get_artifact(db, data: bytes, content_type: str | None) -> GetArtifact:
    from webarchiver.storage.factory import build_artifact_storage
    import hashlib

    content_hash = hashlib.sha256(data).hexdigest()
    size_bytes = len(data)
    existing = (
        db.query(GetArtifact)
        .filter(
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
    key = f"get-artifacts/{content_hash[:2]}/{content_hash}{suffix}"
    stored = storage.put_bytes(key, data, content_type=content_type)
    row = GetArtifact(
        storage_path=stored.storage_key,
        content_hash=stored.content_hash or content_hash,
        size_bytes=stored.size_bytes or size_bytes,
        content_type_code=content_type_codes.get_or_create(db, content_type or "application/octet-stream"),
    )
    db.add(row)
    db.flush()
    return row


def store_pending_network_response(
    db,
    *,
    url_id: int,
    url: str,
    method_name: str,
    body: bytes,
    content_type: str | None,
    status_code: int | None,
    headers: dict | None,
    source_capture_kind: str,
    source_capture_id: int,
) -> PendingNetworkResponse:
    row = PendingNetworkResponse(
        url_id=url_id,
        url=url,
        method_code=request_method_codes.get_or_create(db, method_name),
        source_capture_kind=source_capture_kind,
        source_capture_id=source_capture_id,
        status_code=status_code,
        content_type=content_type,
        headers_json=headers,
        body_bytes=body,
    )
    db.add(row)
    db.flush()
    return row


def consume_pending_network_response(db, url: str, method_name: str = "get") -> PendingNetworkResponse | None:
    url_row = get_or_create_url(db, url, method_name)
    method_code = request_method_codes.get_or_create(db, method_name)
    row = (
        db.query(PendingNetworkResponse)
        .filter(
            PendingNetworkResponse.url_id == url_row.id,
            PendingNetworkResponse.method_code == method_code,
            PendingNetworkResponse.used_at.is_(None),
        )
        .order_by(PendingNetworkResponse.id.desc())
        .one_or_none()
    )
    if row is None:
        return None
    row.used_at = datetime.now(UTC)
    return row
