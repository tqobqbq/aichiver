from __future__ import annotations

from urllib.parse import urlsplit

from webarchiver.db.models import ApexDomain, FullDomain, GetArtifact, Url
from webarchiver.domains import extract_domain_parts
from webarchiver.script_helpers import get_or_create_content_type_code, get_or_create_method_code, get_or_create_scheme_code


def path_with_query(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        return f"{path}?{parts.query}"
    return path


def get_or_create_apex_domain(db, workspace_id: int, url: str) -> ApexDomain | None:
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


def get_or_create_full_domain(db, workspace_id: int, url: str) -> FullDomain | None:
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


def get_or_create_url(db, workspace_id: int, url: str, method_name: str = "get") -> Url:
    full_domain = get_or_create_full_domain(db, workspace_id=workspace_id, url=url)
    scheme_code = get_or_create_scheme_code(db, urlsplit(url).scheme or "https")
    method_code = get_or_create_method_code(db, method_name)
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
            workspace_id=workspace_id,
            full_domain_id=full_domain.id,
            scheme_code=scheme_code,
            method_code=method_code,
            path=path,
            original_url=url,
        )
        db.add(row)
        db.flush()
    return row


def store_get_artifact(db, workspace_id: int, data: bytes, content_type: str | None) -> GetArtifact:
    from webarchiver.storage.factory import build_artifact_storage
    import hashlib

    content_hash = hashlib.sha256(data).hexdigest()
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
        content_type_code=get_or_create_content_type_code(db, content_type or "application/octet-stream"),
    )
    db.add(row)
    db.flush()
    return row
