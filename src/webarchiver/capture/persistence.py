"""Durable identity and settlement proofs for capture facts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Iterable

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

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
from webarchiver.storage.shared import persisted_url_identity


DEFAULT_CAPTURE_VERIFY_BATCH_SIZE = 500
DEFAULT_CAPTURE_LOCK_MAX_ROWS = 500
_CAPTURE_MODELS = {"get": GetCapture, "post": PostCapture}
_CAPTURE_TABLES = {"get": "get_captures", "post": "post_captures"}


class CapturePersistenceError(RuntimeError):
    """A capture graph could not be proven durable and internally complete."""


class CaptureIdentityMismatchError(RuntimeError):
    """A durable capture belongs to a different requested URL."""


@dataclass(frozen=True, slots=True)
class CapturePersistenceIdentity:
    """Store-time fingerprint of one capture and its identity-bearing graph."""

    capture_kind: str
    capture_id: int
    content_hash: str

    def __post_init__(self) -> None:
        kind = _capture_kind(self.capture_kind)
        capture_id = _positive_int(self.capture_id)
        content_hash = str(self.content_hash).strip().casefold()
        if capture_id is None:
            raise ValueError("capture persistence identity requires a positive id")
        if len(content_hash) != 64 or any(
            character not in "0123456789abcdef" for character in content_hash
        ):
            raise ValueError("capture persistence identity requires a SHA-256 hash")
        object.__setattr__(self, "capture_kind", kind)
        object.__setattr__(self, "capture_id", capture_id)
        object.__setattr__(self, "content_hash", content_hash)

    @property
    def key(self) -> tuple[str, int]:
        return self.capture_kind, self.capture_id


def capture_is_persisted(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    expected_url_id: int | None = None,
    expected_url: str | None = None,
    lock_for_settlement: bool = False,
) -> bool:
    """Verify one active capture graph and, optionally, its requested URL."""

    kind = _capture_kind(capture_kind)
    normalized_id = _positive_int(capture_id)
    if normalized_id is None:
        return False
    db.flush()
    key = (kind, normalized_id)
    if key not in _capture_fingerprints(
        db,
        (key,),
        lock_for_settlement=lock_for_settlement,
    ):
        return False

    model = _CAPTURE_MODELS[kind]
    capture = (
        db.query(model)
        .filter(model.id == normalized_id, model.is_deleted.is_(False))
        .populate_existing()
        .one_or_none()
    )
    if capture is None:
        return False
    url_id = _positive_int(getattr(capture, "url_id", None))
    normalized_expected_url_id = (
        _required_positive_int(expected_url_id, "expected_url_id")
        if expected_url_id is not None
        else None
    )
    if normalized_expected_url_id is not None and url_id != normalized_expected_url_id:
        raise CaptureIdentityMismatchError(
            f"{kind} capture {normalized_id} belongs to URL id {url_id}, "
            f"not {normalized_expected_url_id}"
        )
    if expected_url is not None:
        _assert_requested_url(
            db,
            capture_kind=kind,
            capture_id=normalized_id,
            url_id=url_id,
            expected_url=expected_url,
        )
    return True


def capture_persistence_identity(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> CapturePersistenceIdentity:
    """Issue a content receipt immediately after a capture becomes visible."""

    kind = _capture_kind(capture_kind)
    normalized_id = _required_positive_int(capture_id, "capture_id")
    db.flush()
    key = (kind, normalized_id)
    content_hash = _capture_fingerprints(
        db,
        (key,),
        lock_for_settlement=False,
    ).get(key)
    if content_hash is None:
        raise CapturePersistenceError(
            f"capture graph is incomplete: {kind}:{normalized_id}"
        )
    return CapturePersistenceIdentity(kind, normalized_id, content_hash)


def first_unpersisted_capture_identity(
    db: Session,
    identities: Iterable[tuple[str, int]],
    *,
    batch_size: int = DEFAULT_CAPTURE_VERIFY_BATCH_SIZE,
) -> tuple[str, int] | None:
    """Return the first identity whose direct capture graph is incomplete."""

    batch_size = _positive_batch_size(batch_size)
    normalized: list[tuple[str, int]] = []
    for raw_kind, raw_id in identities:
        try:
            kind = _capture_kind(raw_kind)
        except ValueError:
            kind = str(raw_kind).strip().casefold()
            return kind, raw_id if type(raw_id) is int else 0
        capture_id = _positive_int(raw_id)
        if capture_id is None:
            return kind, raw_id if type(raw_id) is int else 0
        normalized.append((kind, capture_id))
    db.flush()
    for start in range(0, len(normalized), batch_size):
        chunk = normalized[start : start + batch_size]
        fingerprints = _capture_fingerprints(
            db,
            chunk,
            lock_for_settlement=False,
        )
        for identity in chunk:
            if identity not in fingerprints:
                return identity
    return None


def first_changed_capture_identity(
    db: Session,
    identities: Iterable[CapturePersistenceIdentity],
    *,
    batch_size: int = DEFAULT_CAPTURE_VERIFY_BATCH_SIZE,
) -> CapturePersistenceIdentity | None:
    """Lock and re-prove capture receipts before the outer transaction settles."""

    batch_size = _positive_batch_size(batch_size)
    typed = list(identities)
    if any(not isinstance(identity, CapturePersistenceIdentity) for identity in typed):
        raise TypeError("capture settlement requires typed identities")
    if len({identity.key for identity in typed}) != len(typed):
        raise CapturePersistenceError("capture settlement contains duplicate identities")
    db.flush()
    for start in range(0, len(typed), batch_size):
        chunk = typed[start : start + batch_size]
        fingerprints = _capture_fingerprints(
            db,
            [identity.key for identity in chunk],
            lock_for_settlement=True,
        )
        for identity in chunk:
            if fingerprints.get(identity.key) != identity.content_hash:
                return identity
    return None


def lock_captures(
    db: Session,
    *,
    capture_kind: str,
    capture_ids: Iterable[int],
    max_rows: int = DEFAULT_CAPTURE_LOCK_MAX_ROWS,
    exclusive: bool = False,
) -> list[object]:
    """Lock active capture rows in stable ID order until transaction end."""

    kind = _capture_kind(capture_kind)
    if not isinstance(exclusive, bool):
        raise TypeError("exclusive must be a bool")
    max_rows = _required_positive_int(max_rows, "max_rows")
    raw_ids = list(capture_ids)
    ids = sorted({_required_positive_int(value, "capture_id") for value in raw_ids})
    if len(ids) != len(raw_ids):
        raise ValueError("capture_ids must contain unique positive integers")
    if len(ids) > max_rows:
        raise CapturePersistenceError("capture settlement lock exceeds its row limit")
    if not ids:
        return []

    db.flush()
    model = _CAPTURE_MODELS[kind]
    dialect = _dialect_name(db)
    query = (
        db.query(model)
        .filter(model.id.in_(ids), model.is_deleted.is_(False))
        .order_by(model.id.asc())
        .populate_existing()
    )
    if dialect == "sqlite":
        db.execute(
            text(
                f"UPDATE {_CAPTURE_TABLES[kind]} SET id = id "
                "WHERE is_deleted = 0 AND id IN :capture_ids"
            ).bindparams(bindparam("capture_ids", expanding=True)),
            {"capture_ids": ids},
        )
    else:
        query = query.with_for_update(read=not exclusive)
    return list(query.all())


def _capture_fingerprints(
    db: Session,
    identities: Iterable[tuple[str, int]],
    *,
    lock_for_settlement: bool,
) -> dict[tuple[str, int], str]:
    keys = list(identities)
    captures: dict[tuple[str, int], object] = {}
    for kind in _CAPTURE_MODELS:
        ids = [capture_id for item_kind, capture_id in keys if item_kind == kind]
        if lock_for_settlement:
            rows = lock_captures(
                db,
                capture_kind=kind,
                capture_ids=ids,
                max_rows=DEFAULT_CAPTURE_VERIFY_BATCH_SIZE,
                exclusive=True,
            )
        else:
            rows = _rows_by_id(
                db,
                _CAPTURE_MODELS[kind],
                ids,
                active_only=True,
                lock=False,
            ).values()
        captures.update({(kind, int(row.id)): row for row in rows})

    get_urls = _related_rows(db, captures, "get", GetUrl, "url_id", active=True, lock=lock_for_settlement)
    post_urls = _related_rows(db, captures, "post", PostUrl, "url_id", active=True, lock=lock_for_settlement)
    urls = {**get_urls, **post_urls}
    full_domains = _rows_by_id(
        db,
        FullDomain,
        _references(urls.values(), "full_domain_id"),
        active_only=True,
        lock=lock_for_settlement,
    )
    apex_domains = _rows_by_id(
        db,
        ApexDomain,
        _references(full_domains.values(), "apex_domain_id"),
        active_only=True,
        lock=lock_for_settlement,
    )
    schemes = _rows_by_id(
        db,
        SchemeCode,
        _references(urls.values(), "scheme_code"),
        active_only=False,
        lock=lock_for_settlement,
    )

    requests = _rows_by_id(
        db,
        RequestBody,
        {
            request_id
            for key, capture in captures.items()
            if key[0] == "post"
            and (request_id := _positive_int(getattr(capture, "request_body_id", None)))
            is not None
        },
        active_only=False,
        lock=lock_for_settlement,
    )
    response_artifact_ids = {
        artifact_id
        for key, capture in captures.items()
        if (
            artifact_id := _positive_int(
                getattr(
                    capture,
                    "artifact_id" if key[0] == "get" else "response_artifact_id",
                    None,
                )
            )
        )
        is not None
    }
    artifacts = _rows_by_id(
        db,
        Artifact,
        response_artifact_ids | _references(requests.values(), "artifact_id"),
        active_only=True,
        lock=lock_for_settlement,
    )
    content_types = _rows_by_id(
        db,
        ContentTypeCode,
        _references(captures.values(), "content_type_code")
        | _references(post_urls.values(), "request_content_type_code")
        | _references(requests.values(), "request_content_type_code"),
        active_only=False,
        lock=lock_for_settlement,
    )

    fingerprints: dict[tuple[str, int], str] = {}
    for key in keys:
        capture = captures.get(key)
        url = urls.get((key[0], _positive_int(getattr(capture, "url_id", None)))) if capture else None
        full_domain = full_domains.get(_positive_int(getattr(url, "full_domain_id", None))) if url else None
        apex = apex_domains.get(_positive_int(getattr(full_domain, "apex_domain_id", None))) if full_domain else None
        scheme = schemes.get(_positive_int(getattr(url, "scheme_code", None))) if url else None
        if not _capture_core_is_complete(capture, url, full_domain, apex, scheme):
            continue

        response_id = _positive_int(
            getattr(capture, "artifact_id" if key[0] == "get" else "response_artifact_id", None)
        )
        response_artifact = artifacts.get(response_id)
        response_type_id = _positive_int(getattr(capture, "content_type_code", None))
        response_type = content_types.get(response_type_id)
        if not _optional_reference_is_complete(
            getattr(capture, "artifact_id" if key[0] == "get" else "response_artifact_id", None),
            response_artifact,
        ) or not _optional_reference_is_complete(
            getattr(capture, "content_type_code", None), response_type
        ) or (response_artifact is not None and not _artifact_is_complete(response_artifact)) or (
            response_type is not None and not _content_type_is_complete(response_type)
        ):
            continue
        if _enum_value(getattr(capture, "status", None)) == "completed" and response_artifact is None:
            continue

        request_payload = None
        if key[0] == "post":
            request = requests.get(_positive_int(getattr(capture, "request_body_id", None)))
            request_artifact = artifacts.get(
                _positive_int(getattr(request, "artifact_id", None)) if request else None
            )
            request_type = content_types.get(
                _positive_int(getattr(request, "request_content_type_code", None)) if request else None
            )
            post_url_type = content_types.get(
                _positive_int(getattr(url, "request_content_type_code", None))
            )
            if (
                request is None
                or request_artifact is None
                or request_type is None
                or post_url_type is None
                or request.request_content_type_code != url.request_content_type_code
                or not _artifact_is_complete(request_artifact)
                or not _content_type_is_complete(request_type)
            ):
                continue
            request_payload = {
                "body": _row(request, ("id", "artifact_id", "request_content_type_code")),
                "artifact": _artifact(request_artifact),
                "content_type": _row(request_type, ("id", "name")),
            }

        payload = {
            "capture_kind": key[0],
            "capture": _capture_payload(capture, key[0]),
            "url": _url_payload(url, full_domain, apex, scheme, content_types),
            "response_artifact": _artifact(response_artifact),
            "response_content_type": _row(response_type, ("id", "name")) if response_type else None,
            "request": request_payload,
        }
        fingerprints[key] = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
    return fingerprints


def _related_rows(
    db: Session,
    captures: dict[tuple[str, int], object],
    kind: str,
    model: type,
    field: str,
    *,
    active: bool,
    lock: bool,
) -> dict[tuple[str, int], object]:
    rows = _rows_by_id(
        db,
        model,
        {
            row_id
            for key, capture in captures.items()
            if key[0] == kind
            and (row_id := _positive_int(getattr(capture, field, None))) is not None
        },
        active_only=active,
        lock=lock,
    )
    return {(kind, row_id): row for row_id, row in rows.items()}


def _rows_by_id(
    db: Session,
    model: type,
    ids: Iterable[int],
    *,
    active_only: bool,
    lock: bool,
) -> dict[int, object]:
    normalized = sorted(set(ids))
    if not normalized:
        return {}
    query = db.query(model).filter(model.id.in_(normalized)).order_by(model.id.asc())
    if active_only:
        query = query.filter(model.is_deleted.is_(False))
    query = query.populate_existing()
    if lock and _dialect_name(db) != "sqlite":
        query = query.with_for_update()
    return {int(row.id): row for row in query.all()}


def _capture_core_is_complete(
    capture: object | None,
    url: object | None,
    full_domain: object | None,
    apex: object | None,
    scheme: object | None,
) -> bool:
    if any(row is None for row in (capture, url, full_domain, apex, scheme)):
        return False
    finished_at = _datetime(getattr(capture, "finished_at", None))
    final_url = getattr(capture, "final_url", None)
    if finished_at is None or not isinstance(final_url, str) or not final_url:
        return False
    original_url = getattr(url, "original_url", None)
    try:
        actual = persisted_url_identity(original_url)
        persisted_url_identity(final_url)
    except (TypeError, ValueError):
        return False
    subdomain = getattr(full_domain, "subdomain", None)
    apex_hostname = getattr(apex, "apex_hostname", None)
    hostname = f"{subdomain}.{apex_hostname}" if subdomain else apex_hostname
    return actual == (
        str(getattr(scheme, "name", "")).casefold(),
        str(hostname).casefold(),
        getattr(url, "path", None),
    )


def _optional_reference_is_complete(reference: object, row: object | None) -> bool:
    if reference is None:
        return row is None
    return _positive_int(reference) is not None and row is not None


def _artifact_is_complete(row: object) -> bool:
    content_hash = getattr(row, "content_hash", None)
    offset = getattr(row, "offset", None)
    size_bytes = getattr(row, "size_bytes", None)
    return (
        _positive_int(getattr(row, "id", None)) is not None
        and _positive_int(getattr(row, "file_id", None)) is not None
        and isinstance(offset, int)
        and not isinstance(offset, bool)
        and offset >= 0
        and isinstance(size_bytes, int)
        and not isinstance(size_bytes, bool)
        and size_bytes >= 0
        and isinstance(content_hash, str)
        and len(content_hash) == 32
        and not set(content_hash).difference("0123456789abcdef")
    )


def _content_type_is_complete(row: object) -> bool:
    name = getattr(row, "name", None)
    return isinstance(name, str) and bool(name.strip())


def _assert_requested_url(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    url_id: int | None,
    expected_url: str,
) -> None:
    model = GetUrl if capture_kind == "get" else PostUrl
    row = (
        db.query(model)
        .filter(model.id == url_id, model.is_deleted.is_(False))
        .one_or_none()
        if url_id is not None
        else None
    )
    try:
        matches = row is not None and persisted_url_identity(
            row.original_url
        ) == persisted_url_identity(expected_url)
    except (TypeError, ValueError):
        matches = False
    if not matches:
        raise CaptureIdentityMismatchError(
            f"{capture_kind} capture {capture_id} does not belong to the requested URL"
        )


def _capture_payload(capture: object, kind: str) -> dict[str, object]:
    fields = [
        "id",
        "url_id",
        "script_id",
        "artifact_processor_script_id",
        "proxy_endpoint_id",
        "trigger_type",
        "status",
        "http_status",
        "content_type_code",
        "final_url",
        "started_at",
        "finished_at",
        "created_at",
        "updated_at",
        "is_deleted",
        "deleted_at",
        "response_artifact_id" if kind == "post" else "artifact_id",
    ]
    if kind == "post":
        fields.append("request_body_id")
    return _row(capture, fields)


def _url_payload(
    url: object,
    full_domain: object,
    apex: object,
    scheme: object,
    post_url_types: dict[int, object],
) -> dict[str, object]:
    fields = [
        "id",
        "full_domain_id",
        "scheme_code",
        "path",
        "original_url",
        "is_deleted",
        "deleted_at",
    ]
    content_type = None
    if isinstance(url, PostUrl):
        fields.append("request_content_type_code")
        content_type = post_url_types.get(
            _positive_int(getattr(url, "request_content_type_code", None))
        )
    return {
        "identity": _row(url, fields),
        "full_domain": _row(
            full_domain,
            ("id", "apex_domain_id", "subdomain", "is_deleted", "deleted_at"),
        ),
        "apex_domain": _row(
            apex,
            ("id", "apex_hostname", "is_deleted", "deleted_at"),
        ),
        "scheme": _row(scheme, ("id", "name")),
        "request_content_type": _row(content_type, ("id", "name")) if content_type else None,
    }


def _artifact(row: object | None) -> dict[str, object] | None:
    return (
        _row(
            row,
            (
                "id",
                "file_id",
                "offset",
                "size_bytes",
                "content_hash",
                "created_at",
                "is_deleted",
                "deleted_at",
            ),
        )
        if row is not None
        else None
    )


def _row(row: object, fields: Iterable[str]) -> dict[str, object]:
    return {field: _canonical(getattr(row, field, None)) for field in fields}


def _canonical(value: object) -> object:
    if isinstance(value, datetime):
        normalized = _datetime(value)
        return normalized.isoformat() if normalized else None
    if isinstance(value, Enum):
        return value.value
    return value


def _datetime(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _references(rows: Iterable[object], field: str) -> set[int]:
    return {
        row_id
        for row in rows
        if (row_id := _positive_int(getattr(row, field, None))) is not None
    }


def _capture_kind(value: object) -> str:
    kind = str(value).strip().casefold()
    if kind not in _CAPTURE_MODELS:
        raise ValueError("capture_kind must be get or post")
    return kind


def _positive_int(value: object) -> int | None:
    return (
        value
        if isinstance(value, int)
        and not isinstance(value, bool)
        and 0 < value <= (2**63) - 1
        else None
    )


def _required_positive_int(value: object, name: str) -> int:
    normalized = _positive_int(value)
    if normalized is None:
        raise ValueError(f"{name} must be a positive integer")
    return normalized


def _positive_batch_size(value: object) -> int:
    return _required_positive_int(value, "batch_size")


def _dialect_name(db: Session) -> str:
    bind = db.get_bind()
    return bind.dialect.name if bind is not None else ""


def _enum_value(value: object) -> object:
    return value.value if isinstance(value, Enum) else value


__all__ = [
    "CaptureIdentityMismatchError",
    "CapturePersistenceError",
    "CapturePersistenceIdentity",
    "capture_is_persisted",
    "capture_persistence_identity",
    "first_changed_capture_identity",
    "first_unpersisted_capture_identity",
    "lock_captures",
]
