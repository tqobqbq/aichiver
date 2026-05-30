from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from urllib.parse import urlsplit

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, ContentTypeCode, GetCapture, PostCapture, TopicFrontierState, Url
from webarchiver.application.payload_digest_index import payload_digest_index_reference_matches
from webarchiver.replay.export import build_dependency_index
from webarchiver.replay.memento import memento_descriptor_for_capture
from webarchiver.storage.factory import build_artifact_storage

MANIFEST_VERSION = "2026-05-11.1"
EXPORT_PACKAGE_VERSION = "2026-05-12.2"
REPLAY_QA_VERSION = "2026-05-12.1"
PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT = 10
PAYLOAD_DIGEST_INDEX_TOP_SHARD_LIMIT = 10


def capture_payload_digest_index_key(
    *,
    payload_digest: str,
    content_length: int,
    content_type: str | None = None,
    shard_count: int = 1024,
) -> dict[str, object]:
    digest = _normalize_xxh3_128_payload_digest(payload_digest)
    if isinstance(content_length, bool) or content_length < 0:
        raise ValueError("content_length must be >= 0")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    digest_prefix = _payload_digest_hex(digest)[:16]
    shard_id = int(digest_prefix, 16) % shard_count
    bucket_bytes = _power_of_two_bucket_bytes(content_length)
    bucket_label = _byte_bucket_label(bucket_bytes)
    content_type_bucket = _content_type_bucket(content_type)

    return {
        "profile": "capture-payload-digest-index-key-v1",
        "digest_algorithm": digest.split(":", 1)[0],
        "payload_digest": digest,
        "digest_prefix": digest_prefix,
        "shard_count": shard_count,
        "shard_id": shard_id,
        "content_length": content_length,
        "content_length_bucket_bytes": bucket_bytes,
        "content_length_bucket": bucket_label,
        "content_type_bucket": content_type_bucket,
        "index_key": f"shard={shard_id:04d}|digest={digest_prefix}|len={bucket_label}|type={content_type_bucket}",
        "raw_url_persisted": False,
        "payload_persisted": False,
        "limitations": [
            "diagnostic_index_key_only",
            "not_runtime_lookup",
            "not_payload_integrity_verification",
            "not_access_control_decision",
        ],
    }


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
    source = "capture_response_artifact_digest"
    limitations = _capture_revisit_limitations()
    references: list[dict[str, object]] = []
    if current_capture_time is not None:
        indexed_references = None
        payload_digest = _artifact_payload_digest(artifact)
        content_length = int(getattr(artifact, "size_bytes", 0) or 0)
        if payload_digest is not None and content_length >= 0:
            try:
                indexed_references = [
                    match.as_reference()
                    for match in payload_digest_index_reference_matches(
                        db,
                        payload_digest=payload_digest,
                        content_length=content_length,
                        capture_kind=capture_kind,
                        capture_id=capture_id,
                        require_earlier_than=current_capture_time,
                        limit=bounded_limit,
                    )
                ]
            except SQLAlchemyError:
                db.rollback()
                limitations.extend(["payload_digest_index_unavailable", "artifact_table_scan_fallback"])
        if indexed_references:
            references = indexed_references
            source = "capture_payload_digest_index"
            limitations = ["persisted_payload_digest_index_metadata_only", *_capture_revisit_limitations()]
        else:
            references = _capture_revisit_reference_matches(
                db,
                capture_kind=capture_kind,
                capture_id=capture_id,
                artifact=artifact,
                limit=bounded_limit,
                require_earlier_than=current_capture_time,
            )
    status = "revisit_candidate" if references else "unique_payload"
    return _capture_revisit_profile_payload(
        status=status,
        source=source,
        capture=_capture_revisit_subject(capture_kind, capture, artifact),
        references=references,
        limitations=limitations,
    )


def _normalize_xxh3_128_payload_digest(payload_digest: str) -> str:
    if not isinstance(payload_digest, str):
        raise ValueError("payload_digest must be an xxh3-128 digest")
    digest = payload_digest.strip().lower()
    if digest.startswith("xxh3-128:"):
        digest_hex = digest.removeprefix("xxh3-128:")
        prefix = "xxh3-128"
    elif digest.startswith("sha256:"):
        digest_hex = digest.removeprefix("sha256:")
        prefix = "sha256"
    else:
        digest_hex = digest
        prefix = "xxh3-128" if len(digest_hex) == 32 else "sha256" if len(digest_hex) == 64 else ""
    if len(digest_hex) not in {32, 64} or any(char not in "0123456789abcdef" for char in digest_hex):
        raise ValueError("payload_digest must be an xxh3-128 or sha256 digest")
    if prefix == "sha256" and len(digest_hex) != 64:
        raise ValueError("payload_digest must be an xxh3-128 or sha256 digest")
    if prefix == "xxh3-128" and len(digest_hex) != 32:
        raise ValueError("payload_digest must be an xxh3-128 or sha256 digest")
    return f"{prefix}:{digest_hex}"


def _payload_digest_hex(payload_digest: str) -> str:
    return payload_digest.split(":", 1)[1] if ":" in payload_digest else payload_digest


def _power_of_two_bucket_bytes(byte_count: int) -> int:
    if byte_count == 0:
        return 0
    return 1 << (byte_count - 1).bit_length()


def _byte_bucket_label(byte_count: int) -> str:
    if byte_count == 0:
        return "0B"
    if byte_count % (1024**2) == 0:
        return f"{byte_count // (1024**2)}MiB"
    if byte_count % 1024 == 0:
        return f"{byte_count // 1024}KiB"
    return f"{byte_count}B"


def _content_type_bucket(content_type: str | None) -> str:
    if not content_type:
        return "unknown"
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type or "unknown"


def _capture_response_artifact(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> tuple[object | None, object | None]:
    if capture_kind == "get":
        capture = _capture_row(db, GetCapture, capture_id)
        if capture is None:
            return (None, None)
        return (capture, _artifact_row(db, Artifact, getattr(capture, "artifact_id", None)))
    if capture_kind == "post":
        capture = _capture_row(db, PostCapture, capture_id)
        if capture is None:
            return (None, None)
        return (capture, _artifact_row(db, Artifact, getattr(capture, "response_artifact_id", None)))
    return (None, None)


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
    payload = {
        "kind": capture_kind,
        "id": int(getattr(capture, "id", 0) or 0),
        "artifact_id": _artifact_id_for_revisit_capture(capture_kind, capture),
        "payload_digest": _artifact_payload_digest(artifact),
        "content_length": int(getattr(artifact, "size_bytes", 0) or 0) if artifact is not None else None,
        "content_type_code": getattr(capture, "content_type_code", None),
        "finished_at": _isoformat_or_none(getattr(capture, "finished_at", None)),
    }
    return payload


def _capture_revisit_reference(capture_kind: str, capture: object, artifact: object) -> dict[str, object]:
    return {
        **_capture_revisit_subject(capture_kind, capture, artifact),
        "http_status": getattr(capture, "http_status", None),
    }


def _artifact_id_for_revisit_capture(capture_kind: str, capture: object) -> int | None:
    if capture_kind == "post":
        artifact_id = getattr(capture, "response_artifact_id", None)
    else:
        artifact_id = getattr(capture, "artifact_id", None)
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


def build_capture_manifest(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    if capture_kind == "get":
        capture = _capture_row(db, GetCapture, capture_id)
        if capture is None:
            return None
        url = _url_row(db, capture.url_id)
        artifacts = [
            _artifact_manifest(
                db,
                role="response",
                table="artifacts",
                model=Artifact,
                artifact_id=capture.artifact_id,
            )
        ]
    elif capture_kind == "post":
        capture = _capture_row(db, PostCapture, capture_id)
        if capture is None:
            return None
        url = _url_row(db, capture.url_id)
        artifacts = [
            _artifact_manifest(
                db,
                role="request",
                table="artifacts",
                model=Artifact,
                artifact_id=capture.request_artifact_id,
            ),
            _artifact_manifest(
                db,
                role="response",
                table="artifacts",
                model=Artifact,
                artifact_id=capture.response_artifact_id,
            ),
        ]
    else:
        return None

    present_artifacts = [artifact for artifact in artifacts if artifact is not None]
    missing_artifacts = _missing_artifact_roles(artifacts)
    capture_payload = _capture_manifest(capture, capture_kind=capture_kind, url=url)
    response_content_type = _lookup_content_type_name(db, capture_payload.get("content_type_code"))
    if response_content_type is None:
        response_content_type = _legacy_response_header_content_type(capture)
    if response_content_type is not None:
        capture_payload["content_type"] = response_content_type
    request_content_type = _lookup_content_type_name(db, capture_payload.get("request_content_type_code"))
    if request_content_type is not None:
        capture_payload["request_content_type"] = request_content_type
    topic_relevance = _topic_relevance_metadata(db, capture.url_id)
    if topic_relevance is not None:
        capture_payload["topic_relevance"] = topic_relevance
    render_url = f"/api/captures/{capture_kind}/{capture.id}/render"
    replay_qa = _replay_qa(
        capture=capture_payload,
        artifacts=present_artifacts,
        missing_artifacts=missing_artifacts,
        render_url=render_url,
    )
    return {
        "manifest_version": MANIFEST_VERSION,
        "capture": capture_payload,
        "artifacts": present_artifacts,
        "replay": {
            "render_url": render_url,
            "replay_ready": replay_qa["status"] == "passed",
            "missing_artifacts": missing_artifacts,
            "memento": memento_descriptor_for_capture(capture, capture_kind=capture_kind, capture_id=int(capture.id)),
        },
        "replay_qa": replay_qa,
    }


def build_capture_export_package(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
    replay_interpretation = _replay_interpretation(db, manifest)
    return {
        "package_kind": "capture_export",
        "package_version": EXPORT_PACKAGE_VERSION,
        "manifest": manifest,
        "files": [_export_file_entry(artifact) for artifact in manifest["artifacts"]],
        "entrypoints": {
            "manifest_url": f"/api/captures/{capture_kind}/{capture_id}/manifest",
            "render_url": manifest["replay"]["render_url"],
        },
        "replay_ready": bool(manifest["replay"]["replay_ready"]),
        "replay_qa": manifest["replay_qa"],
        "replay_interpretation": replay_interpretation,
    }


def build_capture_dependency_index(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
    capture = cast(dict[str, object], manifest["capture"])
    replay_interpretation = _replay_interpretation(db, manifest)
    return {
        "capture": {
            "kind": capture["kind"],
            "id": capture["id"],
            "final_url": capture.get("final_url"),
        },
        "dependency_indexes": replay_interpretation["dependency_indexes"],
        "dependency_index_failures": replay_interpretation["dependency_index_failures"],
        "dependency_qa": replay_interpretation["dependency_qa"],
    }


def _capture_row(db: Session, model: type, capture_id: int) -> object | None:
    return db.query(model).filter(model.id == capture_id, model.is_deleted.is_(False)).one_or_none()


def _artifact_row(db: Session, model: type, artifact_id: int | None) -> object | None:
    if artifact_id is None:
        return None
    return db.query(model).filter(model.id == artifact_id, model.is_deleted.is_(False)).one_or_none()


def _url_row(db: Session, url_id: int) -> object | None:
    return db.query(Url).filter(Url.id == url_id, Url.is_deleted.is_(False)).one_or_none()


def _topic_frontier_state_row(db: Session, url_id: int) -> object | None:
    try:
        return db.query(TopicFrontierState).filter(TopicFrontierState.url_id == url_id).one_or_none()
    except (StopIteration, AssertionError):
        return None


def _topic_relevance_metadata(db: Session, url_id: int) -> dict[str, object] | None:
    frontier_state = _topic_frontier_state_row(db, url_id)
    if frontier_state is None:
        return None
    if not hasattr(frontier_state, "topic_score"):
        return None
    score_breakdown = getattr(frontier_state, "score_breakdown_json", None) or {}
    scorer_version = score_breakdown.get("scorer_version") if isinstance(score_breakdown, dict) else None
    source = score_breakdown.get("source") if isinstance(score_breakdown, dict) else None
    return {
        "topic_score": getattr(frontier_state, "topic_score", 0),
        "uncertainty_score": getattr(frontier_state, "uncertainty_score", 100),
        "priority_score": getattr(frontier_state, "priority_score", 0),
        "scorer_version": scorer_version,
        "source": source or "topic_frontier_state",
        "score_breakdown": score_breakdown,
    }


def _artifact_manifest(
    db: Session,
    *,
    role: str,
    table: str,
    model: type,
    artifact_id: int | None,
) -> dict[str, object] | None:
    artifact = _artifact_row(db, model, artifact_id)
    if artifact is None:
        return None
    return {
        "role": role,
        "table": table,
        "id": artifact.id,
        "storage_path": artifact.storage_path,
        "content_hash": artifact.content_hash,
        "size_bytes": artifact.size_bytes,
    }


def _export_file_entry(artifact: dict[str, object]) -> dict[str, object]:
    return {
        "role": artifact["role"],
        "table": artifact["table"],
        "artifact_id": artifact["id"],
        "storage_path": artifact["storage_path"],
        "content_hash": artifact["content_hash"],
        "size_bytes": artifact["size_bytes"],
    }


def _replay_interpretation(db: Session, manifest: dict[str, object]) -> dict[str, object]:
    dependency_indexes: list[dict[str, object]] = []
    failures: list[dict[str, object]] = []
    storage = None
    capture = cast(dict[str, object], manifest["capture"])
    base_url = capture.get("final_url") or capture.get("original_url")
    for artifact in cast(list[dict[str, object]], manifest["artifacts"]):
        if artifact.get("role") != "response":
            continue
        content_type = _resolve_export_content_type(
            artifact=artifact,
            capture=capture,
        )
        if content_type is None:
            continue
        if storage is None:
            storage = build_artifact_storage()
        try:
            payload = storage.get_bytes(str(artifact["storage_path"]))
        except Exception as exc:  # pragma: no cover - exact storage backend exceptions vary.
            failures.append(
                {
                    "artifact_role": artifact["role"],
                    "artifact_table": artifact["table"],
                    "artifact_id": artifact["id"],
                    "storage_path": artifact["storage_path"],
                    "reason": "artifact_read_failed",
                    "error": type(exc).__name__,
                }
            )
            continue
        dependency_indexes.append(
            {
                "artifact_role": artifact["role"],
                "artifact_table": artifact["table"],
                "artifact_id": artifact["id"],
                "storage_path": artifact["storage_path"],
                "index": build_dependency_index(
                    payload.decode("utf-8", errors="ignore"),
                    content_type=content_type,
                    base_url=str(base_url) if base_url else None,
                ),
            }
        )
    return {
        "dependency_indexes": dependency_indexes,
        "dependency_index_failures": failures,
        "dependency_qa": _dependency_qa(db, dependency_indexes),
    }


def _dependency_qa(db: Session, dependency_indexes: list[dict[str, object]]) -> dict[str, object]:
    dependencies: list[dict[str, object]] = []
    for entry in dependency_indexes:
        index = entry.get("index")
        if not isinstance(index, dict):
            continue
        artifact_id = entry.get("artifact_id")
        for dependency in index.get("dependencies", []):
            if not isinstance(dependency, dict):
                continue
            resolved_url = dependency.get("resolved_url")
            if not isinstance(resolved_url, str) or not resolved_url:
                continue
            dependencies.append(
                {
                    "resolved_url": resolved_url,
                    "source": dependency.get("source"),
                    "artifact_id": artifact_id,
                }
            )

    archived_urls = _archived_final_urls(db) if dependencies else set()
    missing_dependencies = [
        dependency for dependency in dependencies if dependency["resolved_url"] not in archived_urls
    ]
    archived_dependency_count = len(dependencies) - len(missing_dependencies)
    return {
        "status": "passed" if not missing_dependencies else "failed",
        "checked_dependency_count": len(dependencies),
        "archived_dependency_count": archived_dependency_count,
        "missing_dependency_count": len(missing_dependencies),
        "missing_dependencies": missing_dependencies,
        "missing_by_host": _missing_dependencies_by_host(missing_dependencies),
        "missing_by_source": _missing_dependencies_by_source(missing_dependencies),
    }


def _missing_dependencies_by_host(missing_dependencies: list[dict[str, object]]) -> list[dict[str, object]]:
    counts: dict[str, int] = {}
    for dependency in missing_dependencies:
        resolved_url = dependency.get("resolved_url")
        if not isinstance(resolved_url, str):
            continue
        host = urlsplit(resolved_url).netloc
        if not host:
            continue
        counts[host] = counts.get(host, 0) + 1
    return [
        {"host": host, "count": count}
        for host, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _missing_dependencies_by_source(missing_dependencies: list[dict[str, object]]) -> list[dict[str, object]]:
    counts: dict[str, int] = {}
    for dependency in missing_dependencies:
        source = dependency.get("source")
        if not isinstance(source, str) or not source:
            source = "unknown"
        counts[source] = counts.get(source, 0) + 1
    return [
        {"source": source, "count": count}
        for source, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _archived_final_urls(db: Session) -> set[str]:
    urls: set[str] = set()
    for model in (GetCapture, PostCapture):
        for row in db.query(model).filter(model.is_deleted.is_(False)).all():
            final_url = getattr(row, "final_url", None)
            if isinstance(final_url, str) and final_url:
                urls.add(final_url)
    return urls


def _content_type_from_storage_path(storage_path: str) -> str | None:
    normalized = storage_path.split("?", 1)[0].split("#", 1)[0].lower()
    if normalized.endswith((".html", ".htm")):
        return "text/html"
    if normalized.endswith(".css"):
        return "text/css"
    return None


def _resolve_export_content_type(*, artifact: dict[str, object], capture: dict[str, object]) -> str | None:
    content_type = _normalize_content_type_name(
        artifact.get("content_type")
        or capture.get("request_content_type" if artifact.get("role") == "request" else "content_type")
    )
    if content_type is not None:
        return content_type
    return _content_type_from_storage_path(str(artifact.get("storage_path", "")))


def _lookup_content_type_name(db: Session, code_id: object) -> str | None:
    if not isinstance(code_id, int):
        return None
    try:
        row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    except (StopIteration, AssertionError):
        return None
    if row is None:
        return None
    value = getattr(row, "name", None)
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _normalize_content_type_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.split(";", 1)[0].strip().lower()
    return normalized or None


def _normalize_content_type_header(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized or None


def _capture_manifest(capture: object, *, capture_kind: str, url: object | None) -> dict[str, object]:
    payload = {
        "id": capture.id,
        "kind": capture_kind,
        "url_id": capture.url_id,
        "original_url": url.original_url if url else None,
        "final_url": capture.final_url,
        "script_id": capture.script_id,
        "trigger_type": _public_value(capture.trigger_type),
        "status": _public_value(capture.status),
        "http_status": capture.http_status,
        "content_type_code": capture.content_type_code,
        "started_at": capture.started_at.isoformat() if capture.started_at else None,
        "finished_at": capture.finished_at.isoformat() if capture.finished_at else None,
        "used_session_reuse": capture_kind == "post" and getattr(capture, "request_artifact_id", None) is not None,
    }
    request_content_type_code = getattr(capture, "request_content_type_code", None)
    if request_content_type_code is not None:
        payload["request_content_type_code"] = request_content_type_code
    return payload


def _legacy_response_header_content_type(capture: object) -> str | None:
    headers = getattr(capture, "response_headers_json", None)
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == "content-type":
            return _normalize_content_type_header(value)
    return None


def _missing_artifact_roles(artifacts: list[dict[str, object] | None]) -> list[str]:
    roles = ["response"] if len(artifacts) == 1 else ["request", "response"]
    return [role for role, artifact in zip(roles, artifacts) if artifact is None]


def _replay_qa(
    *,
    capture: dict[str, object],
    artifacts: list[dict[str, object]],
    missing_artifacts: list[str],
    render_url: str,
) -> dict[str, object]:
    checks = {
        "response_artifact_present": "response" not in missing_artifacts,
        "required_artifacts_present": not missing_artifacts,
        "artifact_hashes_present": _artifacts_have_hashes(artifacts),
        "artifact_sizes_present": _artifacts_have_sizes(artifacts),
        "render_url_present": bool(render_url),
        "capture_completed": capture["status"] == "completed",
    }
    failures = []
    if not checks["response_artifact_present"]:
        failures.append("response_artifact_missing")
    if not checks["required_artifacts_present"]:
        failures.append("required_artifacts_missing")
    if not checks["artifact_hashes_present"]:
        failures.append("artifact_hashes_missing")
    if not checks["artifact_sizes_present"]:
        failures.append("artifact_sizes_missing")
    if not checks["render_url_present"]:
        failures.append("render_url_missing")
    if not checks["capture_completed"]:
        failures.append("capture_not_completed")
    return {
        "qa_version": REPLAY_QA_VERSION,
        "status": "passed" if not failures else "failed",
        "checks": checks,
        "failures": failures,
    }


def _artifacts_have_hashes(artifacts: list[dict[str, object]]) -> bool:
    return bool(artifacts) and all(
        isinstance(artifact.get("content_hash"), str) and bool(artifact["content_hash"]) for artifact in artifacts
    )


def _artifacts_have_sizes(artifacts: list[dict[str, object]]) -> bool:
    return bool(artifacts) and all(
        type(artifact.get("size_bytes")) is int and artifact["size_bytes"] >= 0 for artifact in artifacts
    )


def _public_value(value: object) -> object:
    return getattr(value, "value", value)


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
