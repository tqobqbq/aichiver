from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from sqlalchemy.orm import Session

from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostArtifact, PostCapture, Url
from webarchiver.replay.export import build_dependency_index
from webarchiver.storage.factory import build_artifact_storage

MANIFEST_VERSION = "2026-05-11.1"
EXPORT_PACKAGE_VERSION = "2026-05-12.2"
REPLAY_QA_VERSION = "2026-05-12.1"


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
                table="get_artifacts",
                model=GetArtifact,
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
                table="post_artifacts",
                model=PostArtifact,
                artifact_id=capture.request_artifact_id,
            ),
            _artifact_manifest(
                db,
                role="response",
                table="get_artifacts",
                model=GetArtifact,
                artifact_id=capture.response_artifact_id,
            ),
        ]
    else:
        return None

    present_artifacts = [artifact for artifact in artifacts if artifact is not None]
    missing_artifacts = _missing_artifact_roles(artifacts)
    capture_payload = _capture_manifest(capture, capture_kind=capture_kind, url=url)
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
        "portable_formats": _portable_formats(manifest),
    }


def build_capture_warc(db: Session, *, capture_kind: str, capture_id: int) -> bytes | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
    records = _warc_record_descriptors(manifest)
    if not records:
        return None
    storage = build_artifact_storage()
    capture = cast(dict[str, object], manifest["capture"])
    warc_date = _warc_date(capture.get("finished_at"))
    chunks = []
    for record in records:
        payload = storage.get_bytes(str(record["storage_path"]))
        chunks.append(_serialize_warc_record(record=record, payload=payload, warc_date=warc_date))
    return b"".join(chunks)


def _capture_row(db: Session, model: type, capture_id: int) -> object | None:
    return db.query(model).filter(model.id == capture_id, model.is_deleted.is_(False)).one_or_none()


def _artifact_row(db: Session, model: type, artifact_id: int | None) -> object | None:
    if artifact_id is None:
        return None
    return db.query(model).filter(model.id == artifact_id, model.is_deleted.is_(False)).one_or_none()


def _url_row(db: Session, url_id: int) -> object | None:
    return db.query(Url).filter(Url.id == url_id, Url.is_deleted.is_(False)).one_or_none()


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
        "content_type_code": artifact.content_type_code,
    }


def _export_file_entry(artifact: dict[str, object]) -> dict[str, object]:
    return {
        "role": artifact["role"],
        "table": artifact["table"],
        "artifact_id": artifact["id"],
        "storage_path": artifact["storage_path"],
        "content_hash": artifact["content_hash"],
        "size_bytes": artifact["size_bytes"],
        "content_type_code": artifact["content_type_code"],
    }


def _portable_formats(manifest: dict[str, object]) -> dict[str, object]:
    records = _warc_record_descriptors(manifest)
    return {
        "warc": {
            "status": "descriptor_ready" if records else "blocked",
            "profile": "warc-1.1-record-descriptor",
            "records": records,
            "missing": [] if records else ["warc_records"],
        },
        "wacz": {
            "status": "not_packaged",
            "reason": "wacz_zip_not_generated",
            "inputs": ["manifest", "files", "warc.records"],
        },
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
            db,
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
    }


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


def _resolve_export_content_type(
    db: Session,
    *,
    artifact: dict[str, object],
    capture: dict[str, object],
) -> str | None:
    for code_id in (artifact.get("content_type_code"), capture.get("content_type_code")):
        content_type = _lookup_content_type_name(db, code_id)
        if content_type is not None:
            return content_type
    content_type = _normalize_content_type_from_headers(capture.get("response_headers_json"))
    if content_type is not None:
        return content_type
    return _content_type_from_storage_path(str(artifact.get("storage_path", "")))


def _lookup_content_type_name(db: Session, code_id: object) -> str | None:
    if not isinstance(code_id, int):
        return None
    row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    if row is None:
        return None
    return _normalize_content_type_name(getattr(row, "name", None))


def _normalize_content_type_from_headers(response_headers_json: object) -> str | None:
    if not isinstance(response_headers_json, dict):
        return None
    for key, value in response_headers_json.items():
        if isinstance(key, str) and key.lower() == "content-type":
            return _normalize_content_type_name(value)
    return None


def _normalize_content_type_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.split(";", 1)[0].strip().lower()
    return normalized or None


def _warc_record_descriptors(manifest: dict[str, object]) -> list[dict[str, object]]:
    capture = cast(dict[str, object], manifest["capture"])
    original_url = capture.get("original_url")
    final_url = capture.get("final_url") or original_url
    records = []
    for artifact in cast(list[dict[str, object]], manifest["artifacts"]):
        role = artifact["role"]
        warc_type = "request" if role == "request" else "response"
        target_uri = original_url if warc_type == "request" else final_url
        records.append(
            {
                "warc_type": warc_type,
                "target_uri": target_uri,
                "artifact_role": role,
                "artifact_table": artifact["table"],
                "artifact_id": artifact["id"],
                "storage_path": artifact["storage_path"],
                "content_hash": artifact["content_hash"],
                "size_bytes": artifact["size_bytes"],
                "content_type_code": artifact["content_type_code"],
            }
        )
    return records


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
        "used_session_reuse": capture.session_credential_id is not None,
    }
    response_headers = getattr(capture, "response_headers_json", None)
    if response_headers is not None:
        payload["response_headers_json"] = response_headers
    return payload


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


def _serialize_warc_record(*, record: dict[str, object], payload: bytes, warc_date: str) -> bytes:
    headers = [
        "WARC/1.1",
        f"WARC-Type: {record['warc_type']}",
        f"WARC-Record-ID: <urn:uuid:{uuid4()}>",
        f"WARC-Date: {warc_date}",
        f"WARC-Target-URI: {record['target_uri']}",
        f"WARC-Payload-Digest: sha256:{record['content_hash']}",
        f"WARC-Block-Digest: sha256:{record['content_hash']}",
        "Content-Type: application/octet-stream",
        f"Content-Length: {len(payload)}",
        "",
        "",
    ]
    return "\r\n".join(headers).encode("ascii") + payload + b"\r\n\r\n"


def _warc_date(value: object) -> str:
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
        except ValueError:
            pass
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
