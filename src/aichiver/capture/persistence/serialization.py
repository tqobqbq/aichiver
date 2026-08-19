"""Canonical serialization for capture graph fingerprints."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from enum import Enum
from uuid import UUID

from aichiver.db.models import PostUrl

from .models import _identifier


def _capture_payload(capture: object, kind: str) -> dict[str, object]:
    fields = [
        "id",
        "url_id",
        "proxy_endpoint_id",
        "http_status",
        "content_type_code",
        "final_url_override",
        "response_artifact_id" if kind == "post" else "artifact_id",
    ]
    if kind == "post":
        fields.append("request_artifact_id")
    return _row(capture, fields)

def _url_payload(
    url: object,
    full_domain: object,
    apex: object,
    post_url_types: dict[int, object],
) -> dict[str, object]:
    fields = [
        "id",
        "full_domain_id",
        "is_https",
        "path_digest",
        "path",
    ]
    content_type = None
    if isinstance(url, PostUrl):
        fields.append("request_content_type_code")
        content_type = post_url_types.get(
            _identifier(getattr(url, "request_content_type_code", None))
        )
    return {
        "identity": _row(url, fields),
        "full_domain": _row(
            full_domain,
            ("id", "apex_domain_id", "subdomain"),
        ),
        "apex_domain": _row(
            apex,
            ("id", "apex_hostname"),
        ),
        "scheme": "https" if url.is_https else "http",
        "request_content_type": (
            _row(content_type, ("id", "name")) if content_type else None
        ),
    }

def _artifact(
    row: object | None,
    artifact_file: object | None,
) -> dict[str, object] | None:
    if row is None:
        return None
    return {
        **_row(
            row,
            (
                "id",
                "file_id",
                "offset",
                "size_bytes",
                "content_hash",
                "created_at",
            ),
        ),
        "file": (
            _row(artifact_file, ("id", "written_bytes"))
            if artifact_file is not None
            else None
        ),
    }

def _row(row: object, fields: Iterable[str]) -> dict[str, object]:
    return {field: _canonical(getattr(row, field, None)) for field in fields}

def _canonical(value: object) -> object:
    if isinstance(value, datetime):
        normalized = _datetime(value)
        return normalized.isoformat() if normalized else None
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value

def _datetime(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

def _references(rows: Iterable[object], field: str) -> set[int]:
    return {
        row_id
        for row in rows
        if (row_id := _identifier(getattr(row, field, None))) is not None
    }
