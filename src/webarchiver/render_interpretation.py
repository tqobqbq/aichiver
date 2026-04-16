from __future__ import annotations

from pathlib import Path
from typing import TypeAlias

from sqlalchemy.orm import Session

from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture
from webarchiver.render_context import RenderContext, RenderContextArtifactMissing, RenderContextNotFound
from webarchiver.storage.factory import build_artifact_storage

RenderContextBuildResult: TypeAlias = RenderContext | RenderContextNotFound | RenderContextArtifactMissing

_PROVENANCE_LABEL = "script_render[get]"


def build_render_context(db: Session, capture_id: int) -> RenderContextBuildResult:
    capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    if capture is None:
        return RenderContextNotFound(kind="capture_not_found", message="Capture not found.")

    artifact_id = getattr(capture, "artifact_id", None)
    artifact = None
    if artifact_id is not None:
        artifact = db.query(GetArtifact).filter(GetArtifact.id == artifact_id, GetArtifact.is_deleted.is_(False)).one_or_none()
    if artifact is None:
        return RenderContextArtifactMissing(message="Artifact not found.", provenance_label=_PROVENANCE_LABEL)

    try:
        raw = _read_artifact_bytes(artifact.storage_path)
    except FileNotFoundError:
        return RenderContextArtifactMissing(
            message=f"Artifact path not found: {artifact.storage_path}",
            provenance_label=_PROVENANCE_LABEL,
        )

    try:
        decoded = raw.decode("utf-8")
        decode_ok = True
        decode_error = None
    except UnicodeDecodeError:
        decoded = None
        decode_ok = False
        decode_error = "utf-8 decode failed"

    content_type = _resolve_content_type(db, capture=capture, artifact=artifact)

    return RenderContext(
        capture_id=capture.id,
        capture_kind="get",
        final_url=capture.final_url,
        artifact_id=artifact.id,
        artifact_storage_path=artifact.storage_path,
        artifact_content_type=content_type,
        decoded_html_or_text=decoded,
        decode_ok=decode_ok,
        decode_error_summary=decode_error,
        is_html_like=_is_html_like(content_type=content_type, decoded_text=decoded),
        finished_at_iso=capture.finished_at.isoformat() if capture.finished_at else None,
        session_reuse_flag=capture.session_credential_id is not None,
        provenance_label=_PROVENANCE_LABEL,
    )


def _read_artifact_bytes(storage_key: str) -> bytes:
    storage = build_artifact_storage()

    get_bytes = getattr(storage, "get_bytes", None)
    if callable(get_bytes):
        return get_bytes(storage_key)

    storage_root = getattr(storage, "root", None)
    if storage_root is not None:
        path = Path(storage_key)
        if not path.is_absolute():
            path = Path(storage_root) / storage_key
        return path.read_bytes()

    client = getattr(storage, "client", None)
    bucket = getattr(storage, "bucket", None)
    if client is not None and bucket:
        from botocore.exceptions import ClientError

        try:
            response = client.get_object(Bucket=bucket, Key=storage_key)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                raise FileNotFoundError(storage_key) from exc
            raise
        return response["Body"].read()

    raise RuntimeError(f"Unsupported artifact storage backend: {type(storage).__name__}")


def _resolve_content_type(db: Session, *, capture: GetCapture, artifact: GetArtifact) -> str | None:
    for code_id in (getattr(artifact, "content_type_code", None), getattr(capture, "content_type_code", None)):
        content_type = _lookup_content_type_name(db, code_id)
        if content_type is not None:
            return content_type

    return _normalize_content_type_from_headers(getattr(capture, "response_headers_json", None))


def _lookup_content_type_name(db: Session, code_id: int | None) -> str | None:
    if code_id is None:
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


def _is_html_like(*, content_type: str | None, decoded_text: str | None) -> bool:
    if decoded_text is None:
        return False
    if content_type and "html" in content_type:
        return True

    snippet = decoded_text.lstrip().lower()
    return snippet.startswith("<!doctype html") or snippet.startswith("<html")
