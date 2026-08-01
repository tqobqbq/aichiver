from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.application.capture_replay_interpretation import build_capture_replay_interpretation
from webarchiver.db.models import Artifact, ContentTypeCode, GetCapture, GetUrl, PostCapture, PostUrl, RequestBody
from webarchiver.http_content_type import normalize_content_type_header
from webarchiver.replay.memento import memento_descriptor_for_capture
from webarchiver.settings import get_settings
from webarchiver.time import unix_seconds
from webarchiver.url_identity import replay_url

MANIFEST_VERSION = "2026-07-29.1"
DEBUG_PACKAGE_VERSION = "2026-07-29.1"
REPLAY_QA_VERSION = "2026-07-29.1"


def build_capture_manifest(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    if capture_kind == "get":
        capture = _capture_row(db, GetCapture, capture_id)
        if capture is None:
            return None
        url = _url_row(db, GetUrl, capture.url_id)
        request_body = None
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
        url = _url_row(db, PostUrl, capture.url_id)
        request_body = _request_body_row(db, capture.request_body_id)
        artifacts = [
            _artifact_manifest(
                db,
                role="request",
                table="artifacts",
                model=Artifact,
                artifact_id=request_body.artifact_id if request_body is not None else None,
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
    capture_payload = _capture_manifest(
        capture,
        capture_kind=capture_kind,
        url=url,
        request_body=request_body,
    )
    response_content_type = _lookup_content_type_name(db, capture_payload.get("content_type_code"))
    if response_content_type is None:
        response_content_type = _legacy_response_header_content_type(capture)
    if response_content_type is not None:
        capture_payload["content_type"] = response_content_type
    request_content_type = _lookup_content_type_name(db, capture_payload.get("request_content_type_code"))
    if request_content_type is not None:
        capture_payload["request_content_type"] = request_content_type
    topic_relevance = _topic_relevance_metadata(url)
    if topic_relevance is not None:
        capture_payload["topic_relevance"] = topic_relevance
    capture_second = unix_seconds(capture.finished_at)
    original_url = getattr(url, "original_url", None)
    render_url = (
        replay_url(get_settings().app_origin, capture_second, original_url)
        if capture_kind == "get" and capture_second is not None and isinstance(original_url, str)
        else None
    )
    replay_qa = _replay_qa(
        capture_kind=capture_kind,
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
            "memento": memento_descriptor_for_capture(
                capture,
                capture_kind=capture_kind,
                original_url=getattr(url, "original_url", None),
            ),
        },
        "replay_qa": replay_qa,
    }


def build_capture_debug_package(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
    replay_interpretation = build_capture_replay_interpretation(db, manifest)
    return {
        "package_kind": "capture_debug_package",
        "package_version": DEBUG_PACKAGE_VERSION,
        "scope": "internal_debug_only",
        "portable_formats": [],
        "manifest": manifest,
        "files": [_debug_file_entry(artifact) for artifact in manifest["artifacts"]],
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
    capture = manifest["capture"]
    if not isinstance(capture, dict):
        return None
    replay_interpretation = build_capture_replay_interpretation(db, manifest)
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


def _url_row(db: Session, model: type, url_id: int) -> object | None:
    return db.query(model).filter(model.id == url_id, model.is_deleted.is_(False)).one_or_none()


def _request_body_row(db: Session, request_body_id: int) -> object | None:
    return db.query(RequestBody).filter(RequestBody.id == request_body_id).one_or_none()


def _topic_relevance_metadata(url: object | None) -> dict[str, object] | None:
    if url is None or not hasattr(url, "topic_score"):
        return None
    return {
        "topic_score": getattr(url, "topic_score", 0),
        "uncertainty_score": getattr(url, "uncertainty", 100),
        "priority_score": getattr(url, "score", 0),
        "source": "get_urls",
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


def _debug_file_entry(artifact: dict[str, object]) -> dict[str, object]:
    return {
        "role": artifact["role"],
        "table": artifact["table"],
        "artifact_id": artifact["id"],
        "storage_path": artifact["storage_path"],
        "content_hash": artifact["content_hash"],
        "size_bytes": artifact["size_bytes"],
    }


def _lookup_content_type_name(db: Session, code_id: object) -> str | None:
    if not isinstance(code_id, int):
        return None
    try:
        row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    except (StopIteration, AssertionError):
        return None
    if row is None:
        return None
    return normalize_content_type_header(getattr(row, "name", None))


def _capture_manifest(
    capture: object,
    *,
    capture_kind: str,
    url: object | None,
    request_body: object | None,
) -> dict[str, object]:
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
        "started_at": unix_seconds(capture.started_at),
        "finished_at": unix_seconds(capture.finished_at),
        # RequestBody records POST identity only; no transport/session provenance is persisted yet.
        "used_session_reuse": False,
    }
    if capture_kind == "post":
        payload["request_body_id"] = capture.request_body_id
        if request_body is not None:
            payload["request_content_type_code"] = request_body.request_content_type_code
    return payload


def _legacy_response_header_content_type(capture: object) -> str | None:
    headers = getattr(capture, "response_headers_json", None)
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == "content-type":
            return normalize_content_type_header(value)
    return None


def _missing_artifact_roles(artifacts: list[dict[str, object] | None]) -> list[str]:
    roles = ["response"] if len(artifacts) == 1 else ["request", "response"]
    return [role for role, artifact in zip(roles, artifacts) if artifact is None]


def _replay_qa(
    *,
    capture_kind: str,
    capture: dict[str, object],
    artifacts: list[dict[str, object]],
    missing_artifacts: list[str],
    render_url: str | None,
) -> dict[str, object]:
    checks = {
        "response_artifact_present": "response" not in missing_artifacts,
        "required_artifacts_present": not missing_artifacts,
        "artifact_hashes_present": _artifacts_have_hashes(artifacts),
        "artifact_sizes_present": _artifacts_have_sizes(artifacts),
        "replay_entrypoint_available": (
            bool(render_url)
            if capture_kind == "get"
            else isinstance(capture.get("finished_at"), int)
        ),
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
    if not checks["replay_entrypoint_available"]:
        failures.append("replay_entrypoint_missing")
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
