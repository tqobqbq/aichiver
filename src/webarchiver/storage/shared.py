from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from urllib.parse import SplitResult, urlsplit

import xxhash
from sqlalchemy import text

from webarchiver.db.codebooks import content_type_codes, request_method_codes, scheme_codes
from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import (
    Artifact,
    ApexDomain,
    FullDomain,
    RequestBody,
    RequestMethodCode,
    SchemeCode,
    Url,
)
from webarchiver.http_content_type import normalize_request_content_type_header
from webarchiver.request_replay import normalize_idempotency_key
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.storage.factory import build_artifact_storage


_ALLOWED_REQUEST_METHODS = frozenset({"get", "post"})
_DEFAULT_PORT_BY_SCHEME = {"http": 80, "https": 443}
_NON_DEFAULT_PORT_PATH_PREFIX = "@port="


def path_with_query(url: str) -> str:
    """Return the persisted request-target identity for an HTTP(S) URL.

    Existing/default-port URLs keep their historical /path?query form. A
    non-default origin port is prefixed outside the valid path-abempty
    namespace, so it cannot collide with a default-port request target while
    remaining compatible with the existing urls.path column.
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


def _validated_request_method(method_name: str) -> str:
    normalized = method_name.strip().lower() if isinstance(method_name, str) else ""
    if normalized not in _ALLOWED_REQUEST_METHODS:
        raise ValueError("request method must be GET or POST")
    return normalized


def _validate_request_body_identity(method_name: str, request_body_id: int | None) -> None:
    if request_body_id is not None and (
        isinstance(request_body_id, bool) or not isinstance(request_body_id, int) or request_body_id < 1
    ):
        raise ValueError("request_body_id must be a positive integer")
    if method_name == "get" and request_body_id is not None:
        raise ValueError("GET URL identity must not include a request body")
    if method_name == "post" and request_body_id is None:
        raise ValueError("POST URL identity requires a request body")


def _validated_request_replay_policy(
    method_name: str,
    *,
    request_retry_safe: bool,
    idempotency_key: object,
) -> tuple[bool, str | None]:
    if not isinstance(request_retry_safe, bool):
        raise TypeError("request_retry_safe must be a boolean")
    normalized_key = normalize_idempotency_key(idempotency_key)
    if idempotency_key is not None and normalized_key is None:
        raise ValueError("Idempotency-Key must not be empty")
    if method_name == "get":
        if request_retry_safe:
            raise ValueError("GET request cannot be marked retry-safe")
        if normalized_key is not None:
            raise ValueError("GET request cannot include an idempotency key")
        return False, None
    return request_retry_safe or normalized_key is not None, normalized_key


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


def find_get_url_by_identity(db, url: str) -> Url | None:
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
        method_code = (
            db.query(RequestMethodCode)
            .filter(RequestMethodCode.name == "get")
            .one_or_none()
        )
        if scheme_code is None or method_code is None:
            return None

        return (
            db.query(Url)
            .filter(
                Url.full_domain_id == full_domain.id,
                Url.scheme_code == scheme_code.id,
                Url.method_code == method_code.id,
                Url.path == _identity_path(parts),
                Url.request_body_id.is_(None),
                Url.is_deleted.is_(False),
            )
            .one_or_none()
        )


def get_or_create_url(
    db,
    url: str,
    method_name: str = "get",
    request_body_id: int | None = None,
    *,
    request_retry_safe: bool = False,
    idempotency_key: str | None = None,
) -> Url:
    parts = _validated_http_url(url)
    normalized_method = _validated_request_method(method_name)
    _validate_request_body_identity(normalized_method, request_body_id)
    normalized_retry_safe, normalized_idempotency_key = (
        _validated_request_replay_policy(
            normalized_method,
            request_retry_safe=request_retry_safe,
            idempotency_key=idempotency_key,
        )
    )

    full_domain = get_or_create_full_domain(db, url=url)
    scheme_code = scheme_codes.get_or_create(db, parts.scheme.lower())
    method_code = request_method_codes.get_or_create(db, normalized_method)
    path = _identity_path(parts)
    def lookup():
        return (
            db.query(Url)
            .filter(
                Url.full_domain_id == full_domain.id,
                Url.scheme_code == scheme_code,
                Url.method_code == method_code,
                Url.path == path,
                Url.request_body_id == request_body_id,
                Url.request_retry_safe == normalized_retry_safe,
                Url.idempotency_key == normalized_idempotency_key,
            )
            .one_or_none()
        )

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(
            db,
            Url(
                full_domain_id=full_domain.id,
                scheme_code=scheme_code,
                method_code=method_code,
                request_body_id=request_body_id,
                request_retry_safe=normalized_retry_safe,
                idempotency_key=normalized_idempotency_key,
                path=path,
                original_url=url,
            ),
            lookup,
        )
    return _revive_soft_deleted(row)


def ingest_discovered_url(
    db,
    url: str,
    method_name: str = "get",
    request_body_id: int | None = None,
) -> Url:
    row = get_or_create_url(db, url, method_name, request_body_id=request_body_id)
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
