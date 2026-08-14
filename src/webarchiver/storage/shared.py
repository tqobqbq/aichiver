from __future__ import annotations

import hashlib
from collections.abc import Collection
from contextlib import nullcontext
from urllib.parse import SplitResult, urlsplit

from sqlalchemy import text

from webarchiver.artifact_identity import (
    artifact_advisory_lock_key,
    artifact_content_key,
)
from webarchiver.db.codebooks import content_type_codes
from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import (
    Artifact,
    ApexDomain,
    FullDomain,
    GetUrl,
    PostUrl,
)
from webarchiver.request_identity import normalize_request_content_type_identity
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.settings import get_settings
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.url_identity import canonical_wire_url


_DEFAULT_PORT_BY_SCHEME = {"http": 80, "https": 443}
_NON_DEFAULT_PORT_PATH_PREFIX = "@port="


def path_with_query(url: str) -> str:
    """Return the persisted request-target identity for an HTTP(S) URL.

    Default ports use the ordinary ``/path?query`` form. A non-default origin
    port is prefixed outside the valid path-abempty namespace so it cannot
    collide with a default-port request target.
    """

    return _identity_path(_validated_http_url(canonical_wire_url(url)))


def persisted_url_identity(url: str) -> tuple[str, str, str]:
    """Return the exact URL identity represented by a persisted URL row.

    Scheme and host are case-insensitive, explicit default ports fold into the
    origin, and the stored request target remains exact: path slash, query
    order, and tracking parameters are not normalized away. Userinfo and
    unsupported/non-HTTP URLs fail validation.
    """

    parts = _validated_http_url(canonical_wire_url(url))
    hostname = parts.hostname
    if hostname is None:  # guarded by _validated_http_url; keeps typing exact
        raise ValueError("URL must include a hostname")
    return (
        parts.scheme.lower(),
        hostname.casefold(),
        _identity_path(parts),
    )


def _identity_path(parts: SplitResult) -> str:
    path = parts.path or "/"
    request_target = f"{path}?{parts.query}" if parts.query else path
    port = parts.port
    if port is None or port == _DEFAULT_PORT_BY_SCHEME[parts.scheme.lower()]:
        return request_target
    return f"{_NON_DEFAULT_PORT_PATH_PREFIX}{port}:{request_target}"


def path_digest(path: str) -> bytes:
    """Return the exact SHA-256 identity digest for a persisted URL path."""

    if not isinstance(path, str):
        raise TypeError("URL identity path must be text")
    return hashlib.sha256(path.encode("utf-8")).digest()


def _validated_http_url(url: str) -> SplitResult:
    if not isinstance(url, str) or not url:
        raise ValueError("URL must be a non-empty string")
    if url != url.strip() or any(ord(character) < 32 for character in url):
        raise ValueError("URL must not contain whitespace or control characters")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ValueError("URL contains an invalid port or hostname") from exc
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORT_BY_SCHEME:
        raise ValueError("URL scheme must be http or https")
    if not parts.hostname:
        raise ValueError("URL must include a hostname")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL userinfo is not supported; persist credentials separately")
    _ = port
    return parts


def _revive_soft_deleted(row):
    if hasattr(row, "is_deleted"):
        row.is_deleted = False
    return row


def _mark_apex_seen_schemes(row: ApexDomain, schemes: Collection[str]) -> None:
    normalized = {scheme.lower() for scheme in schemes if isinstance(scheme, str)}
    if "http" in normalized:
        row.seen_http = True
    if "https" in normalized:
        row.seen_https = True


def get_or_create_apex_domain(db, url: str) -> ApexDomain | None:
    _validated_http_url(url)
    url = canonical_wire_url(url)
    apex, _subdomain = extract_domain_parts(url)
    if not apex:
        return None
    def lookup():
        return db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(db, ApexDomain(apex_hostname=apex), lookup)
    row = _revive_soft_deleted(row)
    _mark_apex_seen_schemes(row, {(urlsplit(url).scheme or "").lower()})
    return row


def get_or_create_full_domain(
    db,
    url: str,
    *,
    seen_schemes: Collection[str] | None = None,
) -> FullDomain | None:
    _validated_http_url(url)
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
    return _revive_soft_deleted(row)


def find_get_url_by_identity(
    db,
    url: str,
    *,
    include_deleted: bool = False,
) -> GetUrl | None:
    """Find an existing canonical GET identity without creating or updating rows."""

    return _find_get_url_by_identity(
        db,
        canonical_wire_url(url),
        include_deleted=include_deleted,
    )


def _find_get_url_by_identity(
    db,
    url: str,
    *,
    include_deleted: bool = False,
) -> GetUrl | None:
    """Find one canonical persisted GET identity exactly."""

    parts = _validated_http_url(url)
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return None

    no_autoflush = getattr(db, "no_autoflush", nullcontext())
    with no_autoflush:
        apex_query = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex)
        if not include_deleted:
            apex_query = apex_query.filter(ApexDomain.is_deleted.is_(False))
        apex_row = apex_query.one_or_none()
        if apex_row is None:
            return None

        full_domain_query = db.query(FullDomain).filter(
            FullDomain.apex_domain_id == apex_row.id,
            FullDomain.subdomain == subdomain,
        )
        if not include_deleted:
            full_domain_query = full_domain_query.filter(FullDomain.is_deleted.is_(False))
        full_domain = full_domain_query.one_or_none()
        if full_domain is None:
            return None

        path = _identity_path(parts)
        url_query = db.query(GetUrl).filter(
            GetUrl.full_domain_id == full_domain.id,
            GetUrl.is_https.is_(parts.scheme.lower() == "https"),
            GetUrl.path_digest == path_digest(path),
            GetUrl.path == path,
        )
        if not include_deleted:
            url_query = url_query.filter(GetUrl.is_deleted.is_(False))
        return url_query.one_or_none()


def get_or_create_url(db, url: str) -> GetUrl:
    """Get-or-create the canonical GET row for an HTTP(S) URL."""

    _validated_http_url(url)
    url = canonical_wire_url(url)
    parts = _validated_http_url(url)
    full_domain = get_or_create_full_domain(db, url=url)
    path = _identity_path(parts)
    digest = path_digest(path)
    is_https = parts.scheme.lower() == "https"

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
    if row is None:
        row = add_or_get_on_conflict(
            db,
            GetUrl(
                full_domain_id=full_domain.id,
                is_https=is_https,
                path_digest=digest,
                path=path,
                original_url=url,
            ),
            lookup,
        )
    return _revive_soft_deleted(row)


def get_or_create_post_url(db, url: str, *, request_content_type: str) -> PostUrl:
    """Get-or-create the POST endpoint row (endpoint identity, no body)."""

    _validated_http_url(url)
    url = canonical_wire_url(url)
    parts = _validated_http_url(url)
    normalized_content_type = normalize_request_content_type_identity(
        request_content_type,
        fixed_boundary=get_settings().multipart_boundary,
    )
    full_domain = get_or_create_full_domain(db, url=url)
    content_type_code = content_type_codes.get_or_create(db, normalized_content_type)
    path = _identity_path(parts)
    digest = path_digest(path)
    is_https = parts.scheme.lower() == "https"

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
                original_url=url,
            ),
            lookup,
        )
    return _revive_soft_deleted(row)


def ingest_discovered_url(db, url: str) -> GetUrl:
    return get_or_create_url(db, url)


def store_artifact(db, data: bytes, content_type: str | None) -> Artifact:
    return _store_content_addressed_artifact(db, data=data, content_type=content_type)


def _lock_artifact_content_key(db, content_key) -> None:
    """Serialize same-content artifact insertion before packfile allocation."""

    db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": artifact_advisory_lock_key(content_key)},
    )


def _store_content_addressed_artifact(db, *, data: bytes, content_type: str | None):
    _ = content_type
    content_key = artifact_content_key(data)
    _lock_artifact_content_key(db, content_key)

    def lookup():
        return (
            db.query(Artifact)
            .filter(Artifact.content_key == content_key)
            .one_or_none()
        )

    existing = lookup()
    if existing:
        return _revive_soft_deleted(existing)

    storage = build_artifact_storage()
    stored = storage.put_bytes(data, db=db)
    candidate = Artifact(
        file_id=int(getattr(stored, "file_id")),
        offset=int(getattr(stored, "offset")),
        content_key=content_key,
    )
    row = add_or_get_on_conflict(
        db,
        candidate,
        lookup,
    )
    return _revive_soft_deleted(row)


def _is_html_content_type(content_type: str | None) -> bool:
    return isinstance(content_type, str) and "html" in content_type.lower()
