from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.artifact_identity import ARTIFACT_HASH_BYTES
from webarchiver.artifact_locator import artifact_id_wire
from webarchiver.application.capture_replay_interpretation import build_capture_replay_interpretation
from webarchiver.capture_identity import (
    capture_duration,
    capture_finished_at,
    capture_id_wire,
)
from webarchiver.db.models import GetUrlState
from webarchiver.replay import capture_lookup
from webarchiver.replay.memento import memento_descriptor_for_capture
from webarchiver.settings import get_settings
from webarchiver.time import unix_seconds
from webarchiver.url_identity import replay_url

MANIFEST_VERSION = "2026-07-29.1"
DEBUG_PACKAGE_VERSION = "2026-07-29.1"
REPLAY_QA_VERSION = "2026-07-29.1"


def build_capture_manifest(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    if capture_kind not in {"get", "post"}:
        return None
    selection = capture_lookup.capture_selection(
        db,
        capture_kind=capture_kind,
        capture_id=capture_id,
    )
    if selection is None:
        return None
    capture = selection.capture
    url = selection.url
    artifacts = []
    if selection.request_artifact is not None:
        artifacts.append(
            _artifact_manifest(selection.request_artifact, role="request")
        )
    artifacts.append(_artifact_manifest(selection.artifact, role="response"))

    missing_artifacts: list[str] = []
    capture_payload = _capture_manifest(
        capture,
        capture_kind=capture_kind,
        original_url=selection.original_url,
        request_content_type_code=(
            int(url.request_content_type_code) if capture_kind == "post" else None
        ),
    )
    capture_payload["content_type"] = selection.response_content_type
    if selection.request_content_type is not None:
        capture_payload["request_content_type"] = selection.request_content_type
    topic_relevance = (
        _topic_relevance_metadata(db, url) if capture_kind == "get" else None
    )
    if topic_relevance is not None:
        capture_payload["topic_relevance"] = topic_relevance
    capture_second = selection.capture_second
    original_url = selection.original_url
    render_url = (
        replay_url(get_settings().app_origin, capture_second, original_url)
        if capture_kind == "get"
        else None
    )
    replay_qa = _replay_qa(
        capture_kind=capture_kind,
        capture=capture_payload,
        artifacts=artifacts,
        missing_artifacts=missing_artifacts,
        render_url=render_url,
    )
    return {
        "manifest_version": MANIFEST_VERSION,
        "capture": capture_payload,
        "artifacts": artifacts,
        "replay": {
            "render_url": render_url,
            "replay_ready": replay_qa["status"] == "passed",
            "missing_artifacts": missing_artifacts,
            "memento": memento_descriptor_for_capture(
                capture,
                capture_kind=capture_kind,
                original_url=original_url,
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
            "manifest_url": (
                f"/api/captures/{capture_kind}/{capture_id_wire(capture_id)}/manifest"
            ),
            "render_url": manifest["replay"]["render_url"],
        },
        "replay_ready": bool(manifest["replay"]["replay_ready"]),
        "replay_qa": manifest["replay_qa"],
        "replay_interpretation": replay_interpretation,
    }


def _topic_relevance_metadata(
    db: Session,
    url: object | None,
) -> dict[str, object] | None:
    url_id = getattr(url, "id", None)
    if isinstance(url_id, bool) or not isinstance(url_id, int):
        return None
    state = (
        db.query(GetUrlState)
        .filter(GetUrlState.url_id == url_id)
        .populate_existing()
        .one_or_none()
    )
    if state is None:
        return None
    return {
        "topic_score": state.topic_score,
        "uncertainty_score": state.uncertainty,
        "priority_score": state.score,
        "source": "get_url_states",
    }


def _artifact_manifest(
    artifact: object,
    *,
    role: str,
) -> dict[str, object]:
    return {
        "role": role,
        "table": "artifacts",
        "id": artifact_id_wire(int(artifact.id)),
        "storage_path": artifact.storage_path,
        "content_hash": _content_hash_hex(artifact.content_hash),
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


def _capture_manifest(
    capture: object,
    *,
    capture_kind: str,
    original_url: str,
    request_content_type_code: int | None,
) -> dict[str, object]:
    finished_at = capture_finished_at(int(capture.id))
    started_at = finished_at - capture_duration(int(capture.id))
    payload = {
        "id": capture_id_wire(int(capture.id)),
        "kind": capture_kind,
        "url_id": capture.url_id,
        "original_url": original_url,
        "final_url": capture.final_url_override or original_url,
        "http_status": capture.http_status,
        "content_type_code": capture.content_type_code,
        "started_at": unix_seconds(started_at),
        "finished_at": unix_seconds(finished_at),
    }
    if capture_kind == "post":
        payload["request_artifact_id"] = artifact_id_wire(
            int(capture.request_artifact_id)
        )
        payload["request_content_type_code"] = request_content_type_code
    return payload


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


def _content_hash_hex(value: object) -> str:
    if (
        isinstance(value, (bytes, bytearray, memoryview))
        and len(value) == ARTIFACT_HASH_BYTES
    ):
        return bytes(value).hex()
    raise TypeError(
        f"Artifact content_hash must be {ARTIFACT_HASH_BYTES}-byte binary data"
    )
