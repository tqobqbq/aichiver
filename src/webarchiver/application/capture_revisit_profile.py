from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, GetCapture, PostCapture


def capture_revisit_candidate_profile(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    limit: int = 5,
) -> dict[str, object] | None:
    if isinstance(limit, bool):
        raise ValueError("limit must be >= 1")
    try:
        parsed_limit = int(limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be >= 1") from exc
    if parsed_limit < 1:
        raise ValueError("limit must be >= 1")
    bounded_limit = min(parsed_limit, 25)
    capture, artifact = _capture_response_artifact(db, capture_kind=capture_kind, capture_id=capture_id)
    if capture is None:
        return None
    if artifact is None:
        return _capture_revisit_profile_payload(
            status="insufficient_evidence",
            capture=_capture_revisit_subject(capture_kind, capture, None),
            references=[],
            limitations=_capture_revisit_limitations(),
        )

    current_capture_time = _datetime_or_none(getattr(capture, "finished_at", None) or getattr(capture, "started_at", None))
    references: list[dict[str, object]] = []
    if current_capture_time is not None:
        references = _capture_revisit_reference_matches(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
            artifact=artifact,
            limit=bounded_limit,
            require_earlier_than=current_capture_time,
        )
    return _capture_revisit_profile_payload(
        status="revisit_candidate" if references else "unique_payload",
        source="capture_response_artifact_digest",
        capture=_capture_revisit_subject(capture_kind, capture, artifact),
        references=references,
        limitations=_capture_revisit_limitations(),
    )


def _capture_response_artifact(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> tuple[object | None, object | None]:
    if capture_kind == "get":
        capture = _capture_row(db, GetCapture, capture_id)
        return (None, None) if capture is None else (capture, _artifact_row(db, getattr(capture, "artifact_id", None)))
    if capture_kind == "post":
        capture = _capture_row(db, PostCapture, capture_id)
        return (None, None) if capture is None else (capture, _artifact_row(db, getattr(capture, "response_artifact_id", None)))
    return (None, None)


def _capture_row(db: Session, model: type, capture_id: int) -> object | None:
    return db.query(model).filter(model.id == capture_id, model.is_deleted.is_(False)).one_or_none()


def _artifact_row(db: Session, artifact_id: int | None) -> object | None:
    if artifact_id is None:
        return None
    return db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()


def _capture_revisit_reference_matches(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    artifact: object,
    limit: int,
    require_earlier_than: object | None = None,
) -> list[dict[str, object]]:
    return [
        _capture_revisit_reference(kind, capture, matched_artifact)
        for kind, capture, matched_artifact in _capture_revisit_reference_match_rows(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
            artifact=artifact,
            limit=limit,
            require_earlier_than=require_earlier_than,
        )
    ]


def _capture_revisit_reference_match_rows(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    artifact: object,
    limit: int,
    require_earlier_than: object | None = None,
) -> list[tuple[str, object, object]]:
    content_hash = str(getattr(artifact, "content_hash", "") or "").lower()
    size_bytes = int(getattr(artifact, "size_bytes", 0) or 0)
    if not content_hash or size_bytes < 0:
        return []
    current_time = _datetime_or_none(require_earlier_than)
    if require_earlier_than is not None and current_time is None:
        return []
    matches: list[tuple[str, object, object]] = []
    get_rows = (
        db.query(GetCapture, Artifact)
        .join(Artifact, Artifact.id == GetCapture.artifact_id)
        .filter(
            Artifact.content_hash == content_hash,
            Artifact.size_bytes == size_bytes,
            Artifact.is_deleted.is_(False),
            GetCapture.is_deleted.is_(False),
        )
        .order_by(GetCapture.finished_at.asc().nullslast(), GetCapture.id.asc())
        .limit(limit + 1)
        .all()
    )
    post_rows = (
        db.query(PostCapture, Artifact)
        .join(Artifact, Artifact.id == PostCapture.response_artifact_id)
        .filter(
            Artifact.content_hash == content_hash,
            Artifact.size_bytes == size_bytes,
            Artifact.is_deleted.is_(False),
            PostCapture.is_deleted.is_(False),
        )
        .order_by(PostCapture.finished_at.asc().nullslast(), PostCapture.id.asc())
        .limit(limit + 1)
        .all()
    )
    for kind, rows in (("get", get_rows), ("post", post_rows)):
        for capture, matched_artifact in rows:
            if kind == capture_kind and int(getattr(capture, "id", 0) or 0) == capture_id:
                continue
            reference_time = _datetime_or_none(
                getattr(capture, "finished_at", None) or getattr(capture, "started_at", None)
            )
            if current_time is not None and (reference_time is None or reference_time >= current_time):
                continue
            matches.append((kind, capture, matched_artifact))
    matches.sort(
        key=lambda item: (
            str(_isoformat_or_none(getattr(item[1], "finished_at", None)) or ""),
            item[0],
            int(getattr(item[1], "id", 0) or 0),
        )
    )
    return matches[:limit]


def _capture_revisit_profile_payload(
    *,
    status: str,
    source: str = "capture_response_artifact_digest",
    capture: dict[str, object],
    references: list[dict[str, object]],
    limitations: list[str],
) -> dict[str, object]:
    first_reference = references[0] if references else None
    return {
        "profile": "capture-payload-reuse-candidate-profile-v1",
        "source": source,
        "status": status,
        "capture": capture,
        "matching_payload_count": len(references),
        "reference_captures": references,
        "payload_reuse_candidate": {
            "eligible": bool(first_reference),
            "payload_persisted": False,
            "refers_to_capture": (
                {"kind": first_reference["kind"], "id": first_reference["id"]} if first_reference else None
            ),
            "match_fields": ["payload_digest", "content_length"],
        },
        "limitations": limitations,
    }


def _capture_revisit_subject(capture_kind: str, capture: object, artifact: object | None) -> dict[str, object]:
    return {
        "kind": capture_kind,
        "id": int(getattr(capture, "id", 0) or 0),
        "artifact_id": _artifact_id_for_revisit_capture(capture_kind, capture),
        "payload_digest": _artifact_payload_digest(artifact),
        "content_length": int(getattr(artifact, "size_bytes", 0) or 0) if artifact is not None else None,
        "content_type_code": getattr(capture, "content_type_code", None),
        "finished_at": _isoformat_or_none(getattr(capture, "finished_at", None)),
    }


def _capture_revisit_reference(capture_kind: str, capture: object, artifact: object) -> dict[str, object]:
    return {
        **_capture_revisit_subject(capture_kind, capture, artifact),
        "http_status": getattr(capture, "http_status", None),
    }


def _artifact_id_for_revisit_capture(capture_kind: str, capture: object) -> int | None:
    artifact_id = getattr(capture, "response_artifact_id" if capture_kind == "post" else "artifact_id", None)
    return int(artifact_id) if isinstance(artifact_id, int) and not isinstance(artifact_id, bool) else None


def _artifact_payload_digest(artifact: object | None) -> str | None:
    if artifact is None:
        return None
    content_hash = str(getattr(artifact, "content_hash", "") or "").strip().lower()
    if len(content_hash) not in {32, 64} or any(char not in "0123456789abcdef" for char in content_hash):
        return None
    algorithm = "xxh3-128" if len(content_hash) == 32 else "sha256"
    return f"{algorithm}:{content_hash}"


def _capture_revisit_limitations() -> list[str]:
    return [
        "digest_match_only",
        "not_payload_byte_compare",
        "not_runtime_deduplication_decision",
        "not_runtime_deduplication_store",
        "raw_url_not_returned",
        "payload_bytes_not_returned",
    ]


def _isoformat_or_none(value: object) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


def _datetime_or_none(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
