"""Capture graph completeness and identity proofs."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy.orm import Session

from aichiver.artifact_identity import ARTIFACT_HASH_BYTES
from aichiver.artifact_locator import unpack_artifact_id
from aichiver.capture_identity import CAPTURE_GENERATOR_SLOT, unpack_capture_id
from aichiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetUrl,
    PostUrl,
    ProxyEndpoint,
)
from aichiver.url_identity import (
    canonical_wire_url,
    path_digest,
    reconstruct_persisted_url,
)

from .models import (
    DEFAULT_CAPTURE_LOCK_MAX_ROWS,
    DEFAULT_CAPTURE_VERIFY_BATCH_SIZE,
    _CAPTURE_MODELS,
    CaptureIdentityMismatchError,
    CapturePersistenceError,
    _artifact_id_or_none,
    _capture_id_or_none,
    _capture_kind,
    _identifier,
    _required_capture_id,
    _required_positive_size,
)
from .serialization import (
    _artifact,
    _capture_payload,
    _references,
    _row,
    _url_payload,
)


def lock_captures(
    db: Session,
    *,
    capture_kind: str,
    capture_ids: Iterable[int],
    max_rows: int = DEFAULT_CAPTURE_LOCK_MAX_ROWS,
    exclusive: bool = False,
) -> list[object]:
    """Lock Capture rows in stable ID order until transaction end."""

    kind = _capture_kind(capture_kind)
    if not isinstance(exclusive, bool):
        raise TypeError("exclusive must be a bool")
    max_rows = _required_positive_size(max_rows, "max_rows")
    raw_ids = list(capture_ids)
    ids = sorted({_required_capture_id(value, "capture_id") for value in raw_ids})
    if len(ids) != len(raw_ids):
        raise ValueError("capture_ids must contain unique Capture identifiers")
    if len(ids) > max_rows:
        raise CapturePersistenceError("capture settlement lock exceeds its row limit")
    if not ids:
        return []

    db.flush()
    model = _CAPTURE_MODELS[kind]
    query = (
        db.query(model)
        .filter(model.id.in_(ids))
        .order_by(model.id.asc())
        .populate_existing()
        .with_for_update(read=not exclusive)
    )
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
                lock=False,
            ).values()
        captures.update({(kind, int(row.id)): row for row in rows})

    get_urls = _related_rows(
        db,
        captures,
        "get",
        GetUrl,
        "url_id",
        lock=lock_for_settlement,
    )
    post_urls = _related_rows(
        db,
        captures,
        "post",
        PostUrl,
        "url_id",
        lock=lock_for_settlement,
    )
    urls = {**get_urls, **post_urls}
    full_domains = _rows_by_id(
        db,
        FullDomain,
        _references(urls.values(), "full_domain_id"),
        lock=lock_for_settlement,
    )
    apex_domains = _rows_by_id(
        db,
        ApexDomain,
        _references(full_domains.values(), "apex_domain_id"),
        lock=lock_for_settlement,
    )
    response_artifact_ids = {
        artifact_id
        for key, capture in captures.items()
        if (
            artifact_id := _artifact_id_or_none(
                getattr(
                    capture,
                    "artifact_id" if key[0] == "get" else "response_artifact_id",
                    None,
                )
            )
        )
        is not None
    }
    request_artifact_ids = {
        artifact_id
        for key, capture in captures.items()
        if key[0] == "post"
        and (
            artifact_id := _artifact_id_or_none(getattr(capture, "request_artifact_id", None))
        )
        is not None
    }
    artifacts = _rows_by_id(
        db,
        Artifact,
        response_artifact_ids | request_artifact_ids,
        lock=lock_for_settlement,
    )
    artifact_files = _rows_by_id(
        db,
        ArtifactFile,
        _references(artifacts.values(), "file_id"),
        lock=lock_for_settlement,
    )
    content_types = _rows_by_id(
        db,
        ContentTypeCode,
        _references(captures.values(), "content_type_code")
        | _references(post_urls.values(), "request_content_type_code"),
        lock=lock_for_settlement,
    )
    proxies = _rows_by_id(
        db,
        ProxyEndpoint,
        _references(captures.values(), "proxy_endpoint_id"),
        lock=lock_for_settlement,
    )

    fingerprints: dict[tuple[str, int], str] = {}
    for key in keys:
        capture = captures.get(key)
        url = (
            urls.get((key[0], _identifier(getattr(capture, "url_id", None))))
            if capture
            else None
        )
        full_domain = (
            full_domains.get(_identifier(getattr(url, "full_domain_id", None)))
            if url
            else None
        )
        apex = (
            apex_domains.get(
                _identifier(getattr(full_domain, "apex_domain_id", None))
            )
            if full_domain
            else None
        )
        proxy_id = _identifier(getattr(capture, "proxy_endpoint_id", None))
        proxy = proxies.get(proxy_id)
        if not _capture_core_is_complete(
            capture,
            url,
            full_domain,
            apex,
            proxy=proxy,
        ):
            continue

        response_id = _artifact_id_or_none(
            getattr(
                capture,
                "artifact_id" if key[0] == "get" else "response_artifact_id",
                None,
            )
        )
        response_artifact = artifacts.get(response_id)
        response_file = artifact_files.get(
            _identifier(getattr(response_artifact, "file_id", None))
        )
        response_type_id = _identifier(getattr(capture, "content_type_code", None))
        response_type = content_types.get(response_type_id)
        if (
            response_id is None
            or response_artifact is None
            or response_type_id is None
            or response_type is None
            or not _artifact_is_complete(response_artifact, response_file)
            or not _content_type_is_complete(response_type)
        ):
            continue

        request_payload = None
        if key[0] == "post":
            request_artifact_id = _artifact_id_or_none(
                getattr(capture, "request_artifact_id", None)
            )
            request_artifact = artifacts.get(request_artifact_id)
            request_file = artifact_files.get(
                _identifier(getattr(request_artifact, "file_id", None))
            )
            request_type_id = _identifier(
                getattr(url, "request_content_type_code", None)
            )
            request_type = content_types.get(request_type_id)
            if (
                request_artifact_id is None
                or request_artifact is None
                or request_type_id is None
                or request_type is None
                or not _artifact_is_complete(request_artifact, request_file)
                or not _content_type_is_complete(request_type)
            ):
                continue
            request_payload = {
                "artifact_id": request_artifact_id,
                "artifact": _artifact(request_artifact, request_file),
                "content_type": _row(request_type, ("id", "name")),
            }

        payload = {
            "capture_kind": key[0],
            "capture": _capture_payload(capture, key[0]),
            "url": _url_payload(url, full_domain, apex, content_types),
            "response_artifact": _artifact(response_artifact, response_file),
            "response_content_type": (
                _row(response_type, ("id", "name")) if response_type else None
            ),
            "request": request_payload,
            "proxy": _row(proxy, ("id",)) if proxy is not None else None,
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
    lock: bool,
) -> dict[tuple[str, int], object]:
    rows = _rows_by_id(
        db,
        model,
        {
            row_id
            for key, capture in captures.items()
            if key[0] == kind
            and (row_id := _identifier(getattr(capture, field, None))) is not None
        },
        lock=lock,
    )
    return {(kind, row_id): row for row_id, row in rows.items()}

def _rows_by_id(
    db: Session,
    model: type,
    ids: Iterable[int],
    *,
    lock: bool,
) -> dict[int, object]:
    normalized = sorted(set(ids))
    if not normalized:
        return {}
    query = db.query(model).filter(model.id.in_(normalized)).order_by(model.id.asc())
    query = query.populate_existing()
    if lock:
        query = query.with_for_update()
    return {int(row.id): row for row in query.all()}

def _capture_core_is_complete(
    capture: object | None,
    url: object | None,
    full_domain: object | None,
    apex: object | None,
    *,
    proxy: object | None,
) -> bool:
    if any(row is None for row in (capture, url, full_domain, apex)):
        return False
    capture_id = _capture_id_or_none(getattr(capture, "id", None))
    if capture_id is None:
        return False
    try:
        parts = unpack_capture_id(capture_id)
    except (TypeError, ValueError, OverflowError):
        return False
    if parts.generator_slot != CAPTURE_GENERATOR_SLOT:
        return False

    raw_proxy_id = getattr(capture, "proxy_endpoint_id", None)
    if raw_proxy_id is None:
        if proxy is not None:
            return False
    else:
        proxy_id = _identifier(raw_proxy_id)
        if (
            proxy_id is None
            or not -32_768 <= proxy_id <= 32_767
            or proxy is None
            or _identifier(getattr(proxy, "id", None)) != proxy_id
        ):
            return False

    final_url_override = getattr(capture, "final_url_override", None)
    subdomain = getattr(full_domain, "subdomain", None)
    apex_hostname = getattr(apex, "apex_hostname", None)
    path = getattr(url, "path", None)
    try:
        actual_url = reconstruct_persisted_url(
            apex_hostname=apex_hostname,
            subdomain=subdomain,
            is_https=getattr(url, "is_https", None),
            path=path,
        )
        if final_url_override is not None:
            if not isinstance(final_url_override, str) or not final_url_override:
                return False
            canonical_override = canonical_wire_url(final_url_override)
            if (
                canonical_override != final_url_override
                or canonical_override == actual_url
            ):
                return False
    except (TypeError, ValueError, UnicodeError):
        return False
    if not isinstance(path, str) or getattr(url, "path_digest", None) != path_digest(
        path
    ):
        return False
    status = getattr(capture, "http_status", None)
    return isinstance(getattr(url, "is_https", None), bool) and (
        status is None
        or (
            isinstance(status, int)
            and not isinstance(status, bool)
            and 100 <= status <= 599
        )
    )

def _artifact_is_complete(row: object, artifact_file: object | None) -> bool:
    artifact_id = _artifact_id_or_none(getattr(row, "id", None))
    if artifact_id is None:
        return False
    file_id, offset = unpack_artifact_id(artifact_id)
    content_key = getattr(row, "content_key", None)
    if not isinstance(content_key, UUID):
        return False
    content_hash = getattr(row, "content_hash", None)
    size_bytes = getattr(row, "size_bytes", None)
    written_bytes = getattr(artifact_file, "written_bytes", None)
    return (
        artifact_file is not None
        and _identifier(getattr(artifact_file, "id", None)) == file_id
        and isinstance(size_bytes, int)
        and not isinstance(size_bytes, bool)
        and size_bytes >= 0
        and isinstance(written_bytes, int)
        and not isinstance(written_bytes, bool)
        and written_bytes >= 0
        and offset <= written_bytes
        and size_bytes <= written_bytes - offset
        and isinstance(content_hash, (bytes, bytearray, memoryview))
        and len(content_hash) == ARTIFACT_HASH_BYTES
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
        db.query(model, FullDomain, ApexDomain)
        .join(FullDomain, FullDomain.id == model.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(model.id == url_id)
        .one_or_none()
        if url_id is not None
        else None
    )
    try:
        matches = row is not None and reconstruct_persisted_url(
            apex_hostname=row[2].apex_hostname,
            subdomain=row[1].subdomain,
            is_https=row[0].is_https,
            path=row[0].path,
        ) == canonical_wire_url(expected_url)
    except (TypeError, ValueError, UnicodeError):
        matches = False
    if not matches:
        raise CaptureIdentityMismatchError(
            f"{capture_kind} capture {capture_id} does not belong to the requested URL"
        )
