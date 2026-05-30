from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.models import CapturePayloadDigestIndex, Artifact, GetCapture, PostCapture


DEFAULT_PAYLOAD_DIGEST_SHARD_COUNT = 1024


@dataclass(frozen=True)
class PayloadDigestIndexReferenceMatch:
    index_row: CapturePayloadDigestIndex

    def as_reference(self) -> dict[str, object]:
        captured_at = _datetime_or_none(self.index_row.captured_at)
        return {
            "kind": self.index_row.capture_kind,
            "id": int(self.index_row.capture_id),
            "artifact_id": int(self.index_row.artifact_id),
            "payload_digest": self.index_row.payload_digest,
            "content_length": int(self.index_row.content_length),
            "content_type_code": self.index_row.content_type_code,
            "finished_at": captured_at.isoformat() if captured_at is not None else None,
        }


def build_capture_payload_digest_index_values(
    capture: object,
    *,
    capture_kind: str,
    artifact: object | None = None,
    shard_count: int = DEFAULT_PAYLOAD_DIGEST_SHARD_COUNT,
) -> dict[str, object] | None:
    capture_id = _positive_int(getattr(capture, "id", None))
    artifact_id = _positive_int(getattr(artifact, "id", None))
    captured_at = _capture_datetime(capture)
    digest = _artifact_payload_digest(artifact)
    content_length = _non_negative_int(getattr(artifact, "size_bytes", None))
    if (
        capture_id is None
        or artifact_id is None
        or captured_at is None
        or digest is None
        or content_length is None
        or isinstance(shard_count, bool)
        or shard_count < 1
    ):
        return None
    digest_hex = _payload_digest_hex(digest)
    digest_prefix = digest_hex[:16]
    return {
        "payload_digest": digest,
        "digest_prefix": digest_prefix,
        "shard_id": int(digest_prefix, 16) % shard_count,
        "content_length": content_length,
        "content_length_bucket_bytes": _power_of_two_bucket_bytes(content_length),
        "content_type_code": _positive_int(
            getattr(artifact, "content_type_code", None) or getattr(capture, "content_type_code", None)
        ),
        "capture_kind": str(capture_kind),
        "capture_id": capture_id,
        "artifact_id": artifact_id,
        "captured_at": captured_at,
    }


def upsert_capture_payload_digest_index(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> CapturePayloadDigestIndex | None:
    nested = db.begin_nested()
    try:
        row = _upsert_capture_payload_digest_index(db, capture_kind=capture_kind, capture_id=capture_id)
        nested.commit()
    except SQLAlchemyError:
        nested.rollback()
        return None
    return row


def _upsert_capture_payload_digest_index(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> CapturePayloadDigestIndex | None:
    capture = _capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if capture is None:
        return None
    artifact = _response_artifact_row(db, capture=capture, capture_kind=capture_kind)
    values = build_capture_payload_digest_index_values(capture, capture_kind=capture_kind, artifact=artifact)
    if values is None:
        return None
    row = (
        db.query(CapturePayloadDigestIndex)
        .filter(
            CapturePayloadDigestIndex.capture_kind == str(capture_kind),
            CapturePayloadDigestIndex.capture_id == int(capture_id),
        )
        .one_or_none()
    )
    if row is None:
        row = CapturePayloadDigestIndex(**values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
    db.flush()
    return row


def payload_digest_index_reference_matches(
    db: Session,
    *,
    payload_digest: str,
    content_length: int,
    capture_kind: str,
    capture_id: int,
    require_earlier_than: datetime,
    limit: int,
) -> list[PayloadDigestIndexReferenceMatch]:
    if isinstance(limit, bool):
        raise ValueError("limit must be >= 1")
    try:
        bounded_limit = min(int(limit), 100)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be >= 1") from exc
    if bounded_limit < 1:
        raise ValueError("limit must be >= 1")
    if isinstance(content_length, bool):
        raise ValueError("content_length must be >= 0")
    try:
        bounded_content_length = int(content_length)
    except (TypeError, ValueError) as exc:
        raise ValueError("content_length must be >= 0") from exc
    if bounded_content_length < 0:
        raise ValueError("content_length must be >= 0")
    normalized_digest = _normalize_xxh3_128_payload_digest(payload_digest)
    digest_prefix = _payload_digest_hex(normalized_digest)[:16]
    captured_before = _datetime_or_none(require_earlier_than)
    if captured_before is None:
        return []
    rows = (
        db.query(CapturePayloadDigestIndex)
        .filter(
            CapturePayloadDigestIndex.digest_prefix == digest_prefix,
            CapturePayloadDigestIndex.payload_digest == normalized_digest,
            CapturePayloadDigestIndex.content_length == bounded_content_length,
            CapturePayloadDigestIndex.captured_at < captured_before,
        )
        .order_by(
            CapturePayloadDigestIndex.captured_at.asc(),
            CapturePayloadDigestIndex.capture_kind.asc(),
            CapturePayloadDigestIndex.capture_id.asc(),
        )
        .limit(bounded_limit + 1)
        .all()
    )
    matches: list[PayloadDigestIndexReferenceMatch] = []
    for row in rows:
        if row.capture_kind == capture_kind and int(row.capture_id) == int(capture_id):
            continue
        matches.append(PayloadDigestIndexReferenceMatch(index_row=row))
        if len(matches) >= bounded_limit:
            break
    return matches


def _capture_row(db: Session, *, capture_kind: str, capture_id: int) -> object | None:
    if capture_kind == "get":
        return db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    if capture_kind == "post":
        return db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    return None


def _response_artifact_row(db: Session, *, capture: object, capture_kind: str) -> object | None:
    artifact_id = getattr(capture, "response_artifact_id" if capture_kind == "post" else "artifact_id", None)
    artifact_id = _positive_int(artifact_id)
    if artifact_id is None:
        return None
    return db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()


def _capture_datetime(capture: object) -> datetime | None:
    return _datetime_or_none(getattr(capture, "finished_at", None) or getattr(capture, "started_at", None))


def _datetime_or_none(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _artifact_payload_digest(artifact: object | None) -> str | None:
    digest = _optional_str(getattr(artifact, "content_hash", None))
    if digest is None:
        return None
    normalized = digest.lower()
    if normalized.startswith("xxh3-128:"):
        digest_hex = normalized.removeprefix("xxh3-128:")
        algorithm = "xxh3-128"
    elif normalized.startswith("sha256:"):
        digest_hex = normalized.removeprefix("sha256:")
        algorithm = "sha256"
    else:
        digest_hex = normalized
        algorithm = "xxh3-128" if len(digest_hex) == 32 else "sha256" if len(digest_hex) == 64 else ""
    if len(digest_hex) not in {32, 64} or any(char not in "0123456789abcdef" for char in digest_hex):
        return None
    if algorithm == "xxh3-128" and len(digest_hex) == 32:
        return f"xxh3-128:{digest_hex}"
    if algorithm == "sha256" and len(digest_hex) == 64:
        return f"sha256:{digest_hex}"
    return None


def _normalize_xxh3_128_payload_digest(payload_digest: str) -> str:
    digest = str(payload_digest).strip().lower()
    if digest.startswith("xxh3-128:"):
        digest_hex = digest.removeprefix("xxh3-128:")
        algorithm = "xxh3-128"
    elif digest.startswith("sha256:"):
        digest_hex = digest.removeprefix("sha256:")
        algorithm = "sha256"
    else:
        digest_hex = digest
        algorithm = "xxh3-128" if len(digest_hex) == 32 else "sha256" if len(digest_hex) == 64 else ""
    if len(digest_hex) not in {32, 64} or any(char not in "0123456789abcdef" for char in digest_hex):
        raise ValueError("payload_digest must be an xxh3-128 or sha256 digest")
    if algorithm == "xxh3-128" and len(digest_hex) == 32:
        return f"xxh3-128:{digest_hex}"
    if algorithm == "sha256" and len(digest_hex) == 64:
        return f"sha256:{digest_hex}"
    raise ValueError("payload_digest must be an xxh3-128 or sha256 digest")


def _payload_digest_hex(payload_digest: str) -> str:
    return payload_digest.split(":", 1)[1] if ":" in payload_digest else payload_digest


def _power_of_two_bucket_bytes(size_bytes: int) -> int:
    if size_bytes <= 1:
        return 1
    return 1 << (int(size_bytes) - 1).bit_length()


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _optional_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None
