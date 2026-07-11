from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from urllib.parse import SplitResult, urlsplit

import xxhash
from sqlalchemy import text

from webarchiver.db.codebooks import content_type_codes, scheme_codes
from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import (
    Artifact,
    ApexDomain,
    FullDomain,
    GetUrl,
    PostUrl,
    RequestBody,
    SchemeCode,
)
from webarchiver.http_content_type import (
    normalize_request_content_type_header,
)
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.storage.factory import build_artifact_storage


_DEFAULT_PORT_BY_SCHEME = {"http": 80, "https": 443}
_NON_DEFAULT_PORT_PATH_PREFIX = "@port="


def path_with_query(url: str) -> str:
    """Return the persisted request-target identity for an HTTP(S) URL.

    Existing/default-port URLs keep their historical /path?query form. A
    non-default origin port is prefixed outside the valid path-abempty
    namespace, so it cannot collide with a default-port request target while
    remaining compatible with the existing path column.
    """

    return _identity_path(_validated_http_url(url))


def persisted_url_identity(url: str) -> tuple[str, str, str]:
    """Return the exact URL identity represented by a persisted URL row.

    Scheme and host are case-insensitive, explicit default ports fold into the
    origin, and the stored request target remains exact: path slash, query
    order, and tracking parameters are not normalized away. Userinfo and
    unsupported/non-HTTP URLs fail validation.
    """

    parts = _validated_http_url(url)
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
    if bool(getattr(row, "is_deleted", False)) or getattr(row, "deleted_at", None) is not None:
        row.is_deleted = False
        row.deleted_at = None
    return row


def get_or_create_apex_domain(db, url: str) -> ApexDomain | None:
    apex, _subdomain = extract_domain_parts(url)
    if not apex:
        return None
    def lookup():
        return db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(db, ApexDomain(apex_hostname=apex), lookup)
    row = _revive_soft_deleted(row)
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


def get_or_create_request_body(db, data: bytes, content_type: str) -> RequestBody:
    normalized_content_type = normalize_request_content_type_header(content_type)
    if not normalized_content_type:
        raise ValueError("request body content type must not be empty")
    artifact = store_artifact(db, data, normalized_content_type)
    request_content_type_code = content_type_codes.get_or_create(db, normalized_content_type)
    def lookup():
        return (
            db.query(RequestBody)
            .filter(
                RequestBody.artifact_id == artifact.id,
                RequestBody.request_content_type_code == request_content_type_code,
            )
            .one_or_none()
        )

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(
            db,
            RequestBody(
                artifact_id=artifact.id,
                request_content_type_code=request_content_type_code,
            ),
            lookup,
        )
    return row


def find_get_url_by_identity(db, url: str) -> GetUrl | None:
    """Find an existing canonical GET identity without creating or updating rows."""

    parts = _validated_http_url(url)
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return None

    no_autoflush = getattr(db, "no_autoflush", nullcontext())
    with no_autoflush:
        apex_row = (
            db.query(ApexDomain)
            .filter(
                ApexDomain.apex_hostname == apex,
                ApexDomain.is_deleted.is_(False),
            )
            .one_or_none()
        )
        if apex_row is None:
            return None

        full_domain = (
            db.query(FullDomain)
            .filter(
                FullDomain.apex_domain_id == apex_row.id,
                FullDomain.subdomain == subdomain,
                FullDomain.is_deleted.is_(False),
            )
            .one_or_none()
        )
        if full_domain is None:
            return None

        scheme_code = (
            db.query(SchemeCode)
            .filter(SchemeCode.name == parts.scheme.lower())
            .one_or_none()
        )
        if scheme_code is None:
            return None

        return (
            db.query(GetUrl)
            .filter(
                GetUrl.full_domain_id == full_domain.id,
                GetUrl.scheme_code == scheme_code.id,
                GetUrl.path == _identity_path(parts),
                GetUrl.is_deleted.is_(False),
            )
            .one_or_none()
        )


def get_or_create_url(db, url: str) -> GetUrl:
    """Get-or-create the canonical GET row for an HTTP(S) URL."""

    parts = _validated_http_url(url)
    full_domain = get_or_create_full_domain(db, url=url)
    scheme_code = scheme_codes.get_or_create(db, parts.scheme.lower())
    path = _identity_path(parts)

    def lookup():
        return (
            db.query(GetUrl)
            .filter(
                GetUrl.full_domain_id == full_domain.id,
                GetUrl.scheme_code == scheme_code,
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
                scheme_code=scheme_code,
                path=path,
                original_url=url,
            ),
            lookup,
        )
    return _revive_soft_deleted(row)


def get_or_create_post_url(db, url: str, *, request_content_type: str) -> PostUrl:
    """Get-or-create the POST endpoint row (endpoint identity, no body)."""

    parts = _validated_http_url(url)
    normalized_content_type = normalize_request_content_type_header(request_content_type)
    if not normalized_content_type:
        raise ValueError("POST endpoint content type must not be empty")
    full_domain = get_or_create_full_domain(db, url=url)
    scheme_code = scheme_codes.get_or_create(db, parts.scheme.lower())
    content_type_code = content_type_codes.get_or_create(db, normalized_content_type)
    path = _identity_path(parts)

    def lookup():
        return (
            db.query(PostUrl)
            .filter(
                PostUrl.full_domain_id == full_domain.id,
                PostUrl.scheme_code == scheme_code,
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
                scheme_code=scheme_code,
                path=path,
                request_content_type_code=content_type_code,
                original_url=url,
            ),
            lookup,
        )
    return _revive_soft_deleted(row)


def ingest_discovered_url(db, url: str) -> GetUrl:
    row = get_or_create_url(db, url)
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


def _lock_artifact_content_hash(db, content_hash: str) -> None:
    """Serialize same-content artifact insertion before packfile allocation on PostgreSQL."""

    get_bind = getattr(db, "get_bind", None)
    bind = get_bind() if callable(get_bind) else None
    if bind is None or bind.dialect.name != "postgresql":
        return
    lock_key = int(content_hash[:16], 16)
    if lock_key >= 1 << 63:
        lock_key -= 1 << 64
    db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": lock_key},
    )


def _store_content_addressed_artifact(db, *, data: bytes, content_type: str | None):
    _ = content_type
    content_hash = xxhash.xxh3_128_hexdigest(data)
    size_bytes = len(data)
    _lock_artifact_content_hash(db, content_hash)

    def lookup():
        return (
            db.query(Artifact)
            .filter(
                Artifact.content_hash == content_hash,
                Artifact.size_bytes == size_bytes,
            )
            .one_or_none()
        )

    existing = lookup()
    if existing:
        was_deleted = bool(existing.is_deleted) or existing.deleted_at is not None
        if not was_deleted:
            return existing

        storage = build_artifact_storage()
        try:
            stored_bytes = storage.get_bytes(existing.storage_path)
        except (FileNotFoundError, OSError, ValueError):
            stored_bytes = None
        if stored_bytes != data:
            # A soft-deleted row may outlive its physical packfile slice. Keep
            # the stable artifact identity, but replace the broken location.
            stored = storage.put_bytes(
                data,
                db=db,
                content_hash=content_hash,
                content_type=content_type,
            )
            existing.file_id = int(getattr(stored, "file_id"))
            existing.offset = int(getattr(stored, "offset"))
            existing.size_bytes = size_bytes
            existing.content_hash = content_hash
        return _revive_soft_deleted(existing)

    storage = build_artifact_storage()
    stored = storage.put_bytes(data, db=db, content_hash=content_hash, content_type=content_type)
    row = add_or_get_on_conflict(
        db,
        Artifact(
            file_id=int(getattr(stored, "file_id")),
            offset=int(getattr(stored, "offset")),
            content_hash=content_hash,
            size_bytes=size_bytes,
        ),
        lookup,
    )
    return _revive_soft_deleted(row)


def _is_html_content_type(content_type: str | None) -> bool:
    return isinstance(content_type, str) and "html" in content_type.lower()
