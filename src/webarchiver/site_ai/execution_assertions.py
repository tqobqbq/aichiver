from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, GetCapture, PostCapture, SiteAiPackage
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.codec_loader import load_codec
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.site_ai.template_tree import assert_extract


def codec_quality(payload: dict[str, object]) -> dict[str, object]:
    quality = payload.get("quality") if isinstance(payload.get("quality"), dict) else {}
    residual_breakdown = payload.get("residual_breakdown") if isinstance(payload.get("residual_breakdown"), dict) else {}
    return {**quality, **residual_breakdown}


def records_with_codec_extraction(
    records: list[dict[str, Any]],
    codec_assert: dict[str, object],
    *,
    payload: dict[str, object],
    url: str,
    script_id: int,
) -> list[dict[str, Any]]:
    extracted = codec_assert.get("extracted")
    if not isinstance(extracted, dict) or not extracted:
        return records
    if len(records) > 1:
        raise SiteAiAssertionError(
            "site AI codec extracted one record but script produced multiple record_view rows",
            failure_kind="record_assert_fail",
            evidence={
                "url": url,
                "status": "codec_record_cardinality_mismatch",
                "script_record_count": len(records),
                "codec_record_count": 1,
            },
        )
    out = records or [{"source_url": url}]
    artifact_id = artifact_id_from_ref(payload.get("artifact_id"))
    for record in out:
        record.setdefault("source_url", url)
        if artifact_id is not None:
            record.setdefault(
                "artifact_refs",
                {
                    "useful_payload": {
                        "artifact_id": artifact_id,
                        "script_id": script_id,
                        "kind": "site_ai_useful_artifact",
                    }
                },
            )
        for field, value in extracted.items():
            if value is not None and value != "":
                record[field] = value
    return out


def assert_codec_capture(
    db: Session,
    *,
    url: str,
    package: SiteAiPackage,
    capture_kind: str,
    capture_id: int,
    script_path: str,
    artifact_storage_factory: Callable[[], Any],
    fallback_payload: dict[str, object] | None = None,
    fallback_html: str | None = None,
) -> dict[str, object] | None:
    if not isinstance(db, Session):
        if fallback_payload is not None:
            return fallback_payload
        if fallback_html and fallback_html.strip():
            assert_codec_structure(package, fallback_html, url=url, script_path=script_path)
        return None
    html = capture_html_for_codec(
        db,
        capture_kind=capture_kind,
        capture_id=capture_id,
        url=url,
        package=package,
        artifact_storage_factory=artifact_storage_factory,
        required=True,
    )
    if html is None:
        if fallback_html and fallback_html.strip():
            assert_codec_structure(package, fallback_html, url=url, script_path=script_path)
        return fallback_payload
    payload = assert_extract(load_codec(Path(package.package_path), script_path=script_path), html).to_json()
    assert_codec_result(payload, url=url, package=package)
    return payload


def capture_html_for_codec(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    url: str,
    package: SiteAiPackage,
    artifact_storage_factory: Callable[[], Any],
    required: bool = True,
) -> str | None:
    _capture, artifact_id, content_type = capture_artifact_ref(db, capture_kind=capture_kind, capture_id=capture_id)
    if artifact_id is None:
        if not required:
            return None
        raise SiteAiAssertionError(
            "site AI codec capture assertion requires a response artifact",
            failure_kind="structure_assert_fail",
            evidence={
                "url": url,
                "package_id": package.id,
                "capture_kind": capture_kind,
                "capture_id": capture_id,
                "status": "codec_artifact_missing",
            },
        )
    artifact = db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
    if artifact is None:
        raise SiteAiAssertionError(
            "site AI codec capture artifact is missing",
            failure_kind="structure_assert_fail",
            evidence={"url": url, "package_id": package.id, "artifact_id": artifact_id, "status": "codec_artifact_missing"},
        )
    try:
        raw = artifact_storage_factory().get_bytes(artifact.storage_path)
    except FileNotFoundError as exc:
        raise SiteAiAssertionError(
            "site AI codec capture artifact bytes are missing",
            failure_kind="structure_assert_fail",
            evidence={
                "url": url,
                "package_id": package.id,
                "artifact_id": artifact_id,
                "storage_path": artifact.storage_path,
                "status": "codec_artifact_missing",
            },
        ) from exc
    html, ok, error = _decode_with_charset_detection(raw, content_type=content_type or "text/html")
    if not ok or html is None:
        raise SiteAiAssertionError(
            "site AI codec capture artifact cannot be decoded",
            failure_kind="structure_assert_fail",
            evidence={
                "url": url,
                "package_id": package.id,
                "artifact_id": artifact_id,
                "decode_error": error,
                "status": "codec_decode_failed",
            },
        )
    return html


def capture_artifact_ref(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> tuple[object | None, int | None, str | None]:
    if capture_kind == "get":
        capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
        return capture, getattr(capture, "artifact_id", None) if capture is not None else None, capture_content_type(db, capture)
    if capture_kind == "post":
        capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
        return capture, getattr(capture, "response_artifact_id", None) if capture is not None else None, capture_content_type(db, capture)
    return None, None, None


def capture_content_type(db: Session, capture: object | None) -> str | None:
    if capture is None:
        return None
    from webarchiver.db.models import ContentTypeCode

    code_id = getattr(capture, "content_type_code", None)
    if code_id is None:
        return None
    row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    value = getattr(row, "name", None) if row is not None else None
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def assert_codec_structure(package: SiteAiPackage, html: str, *, url: str, script_path: str | None = None) -> None:
    result = assert_extract(load_codec(Path(package.package_path), script_path=script_path), html)
    diag = [d.to_json() for d in result.drift[:5]]
    evidence = {
        "url": url,
        "status": result.status,
        "drift": diag,
        "residual_breakdown": result.residual_breakdown,
        "quality": result.quality,
    }
    if result.status in ("route_mismatch", "drift"):
        raise SiteAiAssertionError(
            f"codec structural assert failed: {result.status}",
            failure_kind="structure_assert_fail",
            evidence=evidence,
        )
    if result.status == "extract_incomplete":
        raise SiteAiAssertionError(
            "codec extraction incomplete: a required value is missing",
            failure_kind="record_assert_fail",
            evidence=evidence,
        )


def assert_codec_result(payload: dict[str, object], *, url: str, package: SiteAiPackage) -> None:
    status = str(payload.get("status") or "")
    evidence = {
        "url": url,
        "package_id": package.id,
        "status": status,
        "drift": list(payload.get("drift") or [])[:5],
        "residual_breakdown": payload.get("residual_breakdown") or {},
        "quality": payload.get("quality") or {},
    }
    if status in ("route_mismatch", "drift"):
        raise SiteAiAssertionError(
            f"codec structural assert failed: {status}",
            failure_kind="structure_assert_fail",
            evidence=evidence,
        )
    if status == "extract_incomplete":
        raise SiteAiAssertionError(
            "codec extraction incomplete: a required value is missing",
            failure_kind="record_assert_fail",
            evidence=evidence,
        )


def artifact_exists(db: Session, ref: object) -> bool:
    artifact_id = artifact_id_from_ref(ref)
    if artifact_id is None:
        return True
    return db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none() is not None


def artifact_id_from_ref(ref: object) -> int | None:
    if isinstance(ref, bool):
        return None
    if isinstance(ref, int) and ref > 0:
        return ref
    if isinstance(ref, dict):
        return artifact_id_from_ref(ref.get("artifact_id"))
    if isinstance(ref, str) and ref.startswith("artifact-pack://"):
        parts = ref.removeprefix("artifact-pack://").split("/", 1)
        try:
            return int(parts[0])
        except (TypeError, ValueError):
            return None
    return None


__all__ = [
    "artifact_exists",
    "artifact_id_from_ref",
    "assert_codec_capture",
    "assert_codec_result",
    "assert_codec_structure",
    "capture_artifact_ref",
    "capture_content_type",
    "capture_html_for_codec",
    "codec_quality",
    "records_with_codec_extraction",
]
