from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.application.capture_manifest import build_capture_dependency_index, build_capture_export_package, build_capture_manifest, build_capture_warc, build_capture_wacz, capture_wacz_integrity_profile, capture_content_seen_observation_profile, capture_http_validator_coverage_profile, capture_payload_digest_index_observation_profile, capture_payload_digest_index_key, capture_system_storage_envelope_summary, record_capture_preservation_event, capture_payload_reuse_observation_profile, capture_revisit_candidate_profile
from webarchiver.db.models import CrawlerScript, GetCapture, PostCapture

router = APIRouter(prefix="/api/captures", tags=["captures"])
service = archive_service


@router.get("")
def list_captures(db: Session = Depends(db_session)) -> dict[str, list]:
    get_items = (
        db.query(GetCapture)
        .filter(GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc().nullslast())
        .limit(100)
        .all()
    )
    post_items = (
        db.query(PostCapture)
        .filter(PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc().nullslast())
        .limit(100)
        .all()
    )
    items = [
        {
            "id": item.id,
            "kind": "get",
            "final_url": item.final_url,
            "http_status": item.http_status,
            "captured_at": item.finished_at.isoformat() if item.finished_at else None,
            "script_id": item.script_id,
            "artifact_id": item.artifact_id,
            "content_type_code": item.content_type_code,
        }
        for item in get_items
    ] + [
        {
            "id": item.id,
            "kind": "post",
            "final_url": item.final_url,
            "http_status": item.http_status,
            "captured_at": item.finished_at.isoformat() if item.finished_at else None,
            "script_id": item.script_id,
            "request_artifact_id": item.request_artifact_id,
            "response_artifact_id": item.response_artifact_id,
            "content_type_code": item.content_type_code,
        }
        for item in post_items
    ]
    return {"items": items}


@router.post("/preservation-event-log")
def preservation_event_log_record(
    event_type: str,
    object_identifier: str,
    event_outcome: str = "success",
    event_detail_bucket: str | None = None,
    event_id: str | None = None,
    object_digest: str | None = None,
    payload_digest: str | None = None,
    object_size_bytes: int | None = None,
    linking_agent_identifier: str | None = None,
    linking_object_identifier: str | None = None,
    related_capture_kind: str | None = None,
    related_capture_id: int | None = None,
    artifact_kind: str | None = None,
    artifact_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return record_capture_preservation_event(
            db,
            event_type=event_type,
            object_identifier=object_identifier,
            event_outcome=event_outcome,
            event_detail_bucket=event_detail_bucket,
            event_id=event_id,
            object_digest=object_digest,
            payload_digest=payload_digest,
            object_size_bytes=object_size_bytes,
            linking_agent_identifier=linking_agent_identifier,
            linking_object_identifier=linking_object_identifier,
            related_capture_kind=related_capture_kind,
            related_capture_id=related_capture_id,
            artifact_kind=artifact_kind,
            artifact_id=artifact_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/system-storage-envelope-summary")
def system_storage_envelope_summary(
    expected_capture_count: int = 100_000_000_000,
    average_payload_bytes: int = 65_536,
    revisit_skip_rate: float = 0.70,
    chunk_dedup_ratio: float = 0.30,
    tier_b_bytes_per_capture: int = 8_192,
    tier_a_bytes_per_capture_addition: int = 32_768,
    tier_l_bytes_per_capture_addition: int = 524_288,
    tier_a_promotion_rate: float = 0.02,
    tier_l_promotion_rate: float = 0.001,
    wat_bytes_per_capture: int = 8_192,
    wet_bytes_per_capture: int = 4_096,
    derived_corpus_coverage_rate: float = 0.05,
    baseline_extracted_bytes_per_capture: int = 3_072,
    ai_extracted_bytes_per_capture: int = 512,
    ai_script_coverage_rate: float = 0.6,
) -> dict[str, object]:
    try:
        return capture_system_storage_envelope_summary(
            expected_capture_count=expected_capture_count,
            average_payload_bytes=average_payload_bytes,
            revisit_skip_rate=revisit_skip_rate,
            chunk_dedup_ratio=chunk_dedup_ratio,
            tier_b_bytes_per_capture=tier_b_bytes_per_capture,
            tier_a_bytes_per_capture_addition=tier_a_bytes_per_capture_addition,
            tier_l_bytes_per_capture_addition=tier_l_bytes_per_capture_addition,
            tier_a_promotion_rate=tier_a_promotion_rate,
            tier_l_promotion_rate=tier_l_promotion_rate,
            wat_bytes_per_capture=wat_bytes_per_capture,
            wet_bytes_per_capture=wet_bytes_per_capture,
            derived_corpus_coverage_rate=derived_corpus_coverage_rate,
            baseline_extracted_bytes_per_capture=baseline_extracted_bytes_per_capture,
            ai_extracted_bytes_per_capture=ai_extracted_bytes_per_capture,
            ai_script_coverage_rate=ai_script_coverage_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-digest-index-key")
def payload_digest_index_key(
    payload_digest: str,
    content_length: int,
    content_type: str | None = None,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return capture_payload_digest_index_key(
            payload_digest=payload_digest,
            content_length=content_length,
            content_type=content_type,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-digest-index-observation-profile")
def payload_digest_index_observation_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return capture_payload_digest_index_observation_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/content-seen-observation-profile")
def content_seen_observation_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return capture_content_seen_observation_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/http-validator-coverage-profile")
def http_validator_coverage_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return capture_http_validator_coverage_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-reuse-observation-profile")
def payload_reuse_observation_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return capture_payload_reuse_observation_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/execute")
def execute_capture(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    url = (payload.get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    proxy_id = payload.get("proxy_id")
    try:
        parsed_proxy_id = int(proxy_id) if proxy_id not in (None, "", "none") else None
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="proxy_id must be an integer") from exc
    try:
        if parsed_proxy_id is None:
            return service.capture_url(db, url=url)
        return service.capture_url(db, url=url, proxy_id=parsed_proxy_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{capture_kind}/{capture_id}")
def get_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    if capture_kind == "get":
        capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    else:
        capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    if capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    script = db.query(CrawlerScript).filter(CrawlerScript.id == capture.script_id).one_or_none()
    payload = {
        "id": capture.id,
        "kind": capture_kind,
        "final_url": capture.final_url,
        "http_status": capture.http_status,
        "captured_at": capture.finished_at.isoformat() if capture.finished_at else None,
        "script_id": capture.script_id,
        "script_path": script.script_path if script else None,
        "used_session_reuse": False,
        "content_type_code": capture.content_type_code,
    }
    if capture_kind == "get":
        payload["artifact_id"] = capture.artifact_id
    else:
        payload["request_artifact_id"] = capture.request_artifact_id
        payload["response_artifact_id"] = capture.response_artifact_id
    return payload


@router.get("/{capture_kind}/{capture_id}/manifest")
def capture_manifest(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return manifest


@router.get("/{capture_kind}/{capture_id}/dependency-index")
def capture_dependency_index(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    dependency_index = build_capture_dependency_index(db, capture_kind=capture_kind, capture_id=capture_id)
    if dependency_index is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return dependency_index


@router.get("/{capture_kind}/{capture_id}/export-package")
def export_capture_package(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    package = build_capture_export_package(db, capture_kind=capture_kind, capture_id=capture_id)
    if package is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return package


@router.get("/{capture_kind}/{capture_id}/export.warc")
def export_capture_warc(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> Response:
    payload = build_capture_warc(db, capture_kind=capture_kind, capture_id=capture_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return Response(
        content=payload,
        media_type="application/warc",
        headers={"Content-Disposition": f'attachment; filename="capture-{capture_kind}-{capture_id}.warc"'},
    )


@router.get("/{capture_kind}/{capture_id}/export.wacz")
def export_capture_wacz(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> Response:
    payload = build_capture_wacz(db, capture_kind=capture_kind, capture_id=capture_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return Response(
        content=payload,
        media_type="application/wacz",
        headers={"Content-Disposition": f'attachment; filename="capture-{capture_kind}-{capture_id}.wacz"'},
    )


@router.get("/{capture_kind}/{capture_id}/wacz-integrity-profile")
def export_capture_wacz_integrity_profile(
    capture_kind: str,
    capture_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    payload = build_capture_wacz(db, capture_kind=capture_kind, capture_id=capture_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return capture_wacz_integrity_profile(payload)


@router.get("/{capture_kind}/{capture_id}/revisit-candidate-profile")
def export_capture_revisit_candidate_profile(
    capture_kind: str,
    capture_id: int,
    limit: int = 5,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        profile = capture_revisit_candidate_profile(db, capture_kind=capture_kind, capture_id=capture_id, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if profile is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return profile


@router.get("/{capture_kind}/{capture_id}/render", response_class=HTMLResponse)
def render_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> str:
    return service.render_capture(db, capture_kind=capture_kind, capture_id=capture_id)
