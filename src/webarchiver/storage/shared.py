from __future__ import annotations

from collections.abc import Collection
from contextlib import nullcontext
from urllib.parse import urlsplit

from sqlalchemy import text

from webarchiver.artifact_identity import (
    artifact_advisory_lock_key,
    artifact_content_key,
)
from webarchiver.artifact_locator import pack_artifact_id
from webarchiver.db.codebooks import content_type_codes
from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import (
    Artifact,
    ApexDomain,
    ContentTypeCode,
    FullDomain,
    GetUrl,
    GetUrlState,
    PostUrl,
)
from webarchiver.request_identity import normalize_request_content_type_identity
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.settings import get_settings
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.url_identity import (
    canonical_wire_url,
    path_digest,
    persisted_url_identity,
)


def _mark_apex_seen_schemes(row: ApexDomain, schemes: Collection[str]) -> None:
    normalized = {scheme.lower() for scheme in schemes if isinstance(scheme, str)}
    if "http" in normalized:
        row.seen_http = True
    if "https" in normalized:
        row.seen_https = True


def get_or_create_apex_domain(db, url: str) -> ApexDomain | None:
    url = canonical_wire_url(url)
    apex, _subdomain = extract_domain_parts(url)
    if not apex:
        return None

    def lookup():
        return (
            db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        )

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(db, ApexDomain(apex_hostname=apex), lookup)
    _mark_apex_seen_schemes(row, {(urlsplit(url).scheme or "").lower()})
    return row


def get_or_create_full_domain(
    db,
    url: str,
    *,
    seen_schemes: Collection[str] | None = None,
) -> FullDomain | None:
    url = canonical_wire_url(url)
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return None
    apex_row = get_or_create_apex_domain(db, url=url)
    if seen_schemes is not None:
        _mark_apex_seen_schemes(apex_row, seen_schemes)

    def lookup():
        return (
            db.query(FullDomain)
            .filter(
                FullDomain.apex_domain_id == apex_row.id,
                FullDomain.subdomain == subdomain,
            )
            .one_or_none()
        )

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(
            db,
            FullDomain(apex_domain_id=apex_row.id, subdomain=subdomain),
            lookup,
        )
    return row


def find_get_url_by_identity(
    db,
    url: str,
) -> GetUrl | None:
    """Find a canonical GET identity without creating or updating rows."""

    canonical = canonical_wire_url(url)
    scheme, _hostname, path = persisted_url_identity(canonical)
    apex, subdomain = extract_domain_parts(canonical)
    if not apex:
        return None

    no_autoflush = getattr(db, "no_autoflush", nullcontext())
    with no_autoflush:
        return (
            db.query(GetUrl)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(
                ApexDomain.apex_hostname == apex,
                FullDomain.subdomain == subdomain,
                GetUrl.is_https.is_(scheme == "https"),
                GetUrl.path_digest == path_digest(path),
                GetUrl.path == path,
            )
            .one_or_none()
        )


def find_post_url_by_identity(
    db,
    url: str,
    request_content_type: str,
) -> PostUrl | None:
    """Find one POST endpoint identity with a single read-only join query."""

    canonical = canonical_wire_url(url)
    scheme, _hostname, path = persisted_url_identity(canonical)
    apex, subdomain = extract_domain_parts(canonical)
    if not apex:
        return None
    normalized_content_type = normalize_request_content_type_identity(
        request_content_type,
        fixed_boundary=get_settings().multipart_boundary,
    )
    no_autoflush = getattr(db, "no_autoflush", nullcontext())
    with no_autoflush:
        return (
            db.query(PostUrl)
            .join(FullDomain, FullDomain.id == PostUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .join(
                ContentTypeCode,
                ContentTypeCode.id == PostUrl.request_content_type_code,
            )
            .filter(
                ApexDomain.apex_hostname == apex,
                FullDomain.subdomain == subdomain,
                PostUrl.is_https.is_(scheme == "https"),
                PostUrl.path_digest == path_digest(path),
                PostUrl.path == path,
                ContentTypeCode.name == normalized_content_type,
            )
            .one_or_none()
        )


def get_or_create_url(db, url: str) -> GetUrl:
    """Get-or-create the canonical GET row for an HTTP(S) URL."""

    url = canonical_wire_url(url)
    scheme, _hostname, path = persisted_url_identity(url)
    full_domain = get_or_create_full_domain(db, url=url)
    digest = path_digest(path)
    is_https = scheme == "https"

    def lookup():
        return (
            db.query(GetUrl)
            .filter(
                GetUrl.full_domain_id == full_domain.id,
                GetUrl.is_https.is_(is_https),
                GetUrl.path_digest == digest,
                GetUrl.path == path,
            )
            .one_or_none()
        )

    row = lookup()
    if row is not None:
        if db.get(GetUrlState, int(row.id)) is None:
            raise RuntimeError("persisted GET URL is missing its 1:1 state row")
        return row

    candidate = GetUrl(
        full_domain_id=full_domain.id,
        is_https=is_https,
        path_digest=digest,
        path=path,
    )
    row = add_or_get_on_conflict(
        db,
        candidate,
        lookup,
    )
    if row is candidate:
        db.add(GetUrlState(url_id=int(row.id)))
        db.flush()
    elif db.get(GetUrlState, int(row.id)) is None:
        raise RuntimeError("persisted GET URL is missing its 1:1 state row")
    return row


def get_or_create_post_url(db, url: str, *, request_content_type: str) -> PostUrl:
    """Get-or-create the POST endpoint row (endpoint identity, no body)."""

    url = canonical_wire_url(url)
    scheme, _hostname, path = persisted_url_identity(url)
    normalized_content_type = normalize_request_content_type_identity(
        request_content_type,
        fixed_boundary=get_settings().multipart_boundary,
    )
    full_domain = get_or_create_full_domain(db, url=url)
    content_type_code = content_type_codes.get_or_create(db, normalized_content_type)
    digest = path_digest(path)
    is_https = scheme == "https"

    def lookup():
        return (
            db.query(PostUrl)
            .filter(
                PostUrl.full_domain_id == full_domain.id,
                PostUrl.is_https.is_(is_https),
                PostUrl.path_digest == digest,
                PostUrl.path == path,
                PostUrl.request_content_type_code == content_type_code,
            )
            .one_or_none()
        )

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(
            db,
            PostUrl(
                full_domain_id=full_domain.id,
                is_https=is_https,
                path_digest=digest,
                path=path,
                request_content_type_code=content_type_code,
            ),
            lookup,
        )
    return row


def store_artifact(db, data: bytes, content_type: str | None) -> Artifact:
    return _store_content_addressed_artifact(db, data=data)


def _lock_artifact_content_key(db, content_key) -> None:
    """Serialize same-content artifact insertion before packfile allocation."""

    db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": artifact_advisory_lock_key(content_key)},
    )


def _store_content_addressed_artifact(db, *, data: bytes):
    content_key = artifact_content_key(data)
    _lock_artifact_content_key(db, content_key)

    def lookup():
        return (
            db.query(Artifact).filter(Artifact.content_key == content_key).one_or_none()
        )

    existing = lookup()
    if existing:
        return existing

    storage = build_artifact_storage()
    stored = storage.put_bytes(data, db=db)
    candidate = Artifact(
        id=pack_artifact_id(
            int(getattr(stored, "file_id")),
            int(getattr(stored, "offset")),
        ),
        content_key=content_key,
    )
    row = add_or_get_on_conflict(
        db,
        candidate,
        lookup,
    )
    return row


def _is_html_content_type(content_type: str | None) -> bool:
    return isinstance(content_type, str) and "html" in content_type.lower()
