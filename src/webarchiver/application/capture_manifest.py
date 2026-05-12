from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import GetArtifact, GetCapture, PostArtifact, PostCapture, Url

MANIFEST_VERSION = "2026-05-11.1"
EXPORT_PACKAGE_VERSION = "2026-05-12.1"


def build_capture_manifest(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    if capture_kind == "get":
        capture = _capture_row(db, GetCapture, capture_id)
        if capture is None:
            return None
        url = _url_row(db, capture.url_id)
        artifacts = [_artifact_manifest(db, role="response", table="get_artifacts", model=GetArtifact, artifact_id=capture.artifact_id)]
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
    return {
        "manifest_version": MANIFEST_VERSION,
        "capture": _capture_manifest(capture, capture_kind=capture_kind, url=url),
        "artifacts": present_artifacts,
        "replay": {
            "render_url": f"/api/captures/{capture_kind}/{capture.id}/render",
            "replay_ready": "response" not in missing_artifacts,
            "missing_artifacts": missing_artifacts,
        },
    }


def build_capture_export_package(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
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
    }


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


def _capture_manifest(capture: object, *, capture_kind: str, url: object | None) -> dict[str, object]:
    return {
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


def _missing_artifact_roles(artifacts: list[dict[str, object] | None]) -> list[str]:
    roles = ["response"] if len(artifacts) == 1 else ["request", "response"]
    return [role for role, artifact in zip(roles, artifacts) if artifact is None]


def _public_value(value: object) -> object:
    return getattr(value, "value", value)
