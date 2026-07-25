from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import xxhash
from sqlalchemy import text
from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, GetCapture, PostCapture, SiteAiPackage
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.codec_loader import load_codec
from webarchiver.site_ai.contracts import TemplateContract
from webarchiver.site_ai.artifact_refs import artifact_reference_identity
from webarchiver.site_ai.drift_hints import drift_hint
from webarchiver.site_ai.errors import SiteAiArtifactIntegrityError
from webarchiver.site_ai.runtime_assertions import (
    SiteAiAssertionError,
    project_record_view,
)
from webarchiver.site_ai.template_tree import assert_extract
from webarchiver.storage.local_backend import PackfileLocation


_DRIFT_INLINE_LIMIT = 200   # size fuse: decides *where* the full list lives, never whether the LLM gets it
_DRIFT_INLINE_HEAD = 50


def drift_evidence(drift: list[dict], *, package_path: str | None = None) -> dict[str, object]:
    """Full-fidelity drift evidence: the complete structured DriftItem list, inline.

    Beyond the inline fuse the full list is dumped to a ``reviews/`` sidecar and the
    evidence carries the head plus a ``drift_ref`` path — the repair LLM always has
    reference-reachable access to every item.
    """
    items = list(drift)
    evidence: dict[str, object] = {"drift": items, "drift_total": len(items)}
    hint = drift_hint(items)
    if hint:
        evidence["drift_hint"] = hint
    if len(items) > _DRIFT_INLINE_LIMIT and package_path:
        evidence["drift"] = items[:_DRIFT_INLINE_HEAD]
        evidence["drift_ref"] = _dump_drift_sidecar(items, package_path)
    return evidence


def _dump_drift_sidecar(items: list[dict], package_path: str) -> str:
    reviews = Path(package_path) / "reviews"
    reviews.mkdir(parents=True, exist_ok=True)
    path = reviews / f"failure-{uuid4().hex[:16]}.json"
    payload = {
        "profile": "site-ai-drift-sidecar-v1",
        "drift_total": len(items),
        "drift_hint": drift_hint(items),
        "drift": items,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return str(path)


def codec_quality(payload: dict[str, object]) -> dict[str, object]:
    quality = payload.get("quality") if isinstance(payload.get("quality"), dict) else {}
    residual_breakdown = payload.get("residual_breakdown") if isinstance(payload.get("residual_breakdown"), dict) else {}
    return {**quality, **residual_breakdown}


def records_with_codec_extraction(
    records: list[dict[str, Any]],
    codec_assert: dict[str, object],
    *,
    db: Session | None,
    payload: dict[str, object],
    url: str,
    script_id: int,
    runtime_enrichment_fields: tuple[str, ...] | list[str] = (),
    codec_owned_fields: tuple[str, ...] | list[str] = (),
    contract: TemplateContract | None = None,
) -> list[dict[str, Any]]:
    extracted = codec_assert.get("extracted")
    if not isinstance(extracted, dict):
        extracted = {}
    raw_extracted = extracted
    can_project = contract is not None and callable(
        getattr(contract, "resolve_record", None)
    )
    if can_project:
        # Resolve root-oneof forms and discard mechanical codec paths before
        # merging into the public record.  The codec assertion remains the
        # source of truth for reconstruction; the contract is the source of
        # truth for what is persisted.
        projected = project_record_view(
            {"source_url": url, **extracted},
            contract,
        )
        extracted = {
            key: value
            for key, value in projected.items()
            if key not in {"source_url", "artifact_refs", "crawl_time", "_codec_quality"}
            and not key.startswith("_")
        }
    if not extracted and not codec_owned_fields:
        return (
            [project_record_view(record, contract) for record in records]
            if can_project
            else records
        )
    overlap = sorted(set(raw_extracted) & set(runtime_enrichment_fields))
    if overlap:
        raise SiteAiAssertionError(
            "runtime enrichment collides with codec-owned fields",
            failure_kind="record_assert_fail",
            evidence={
                "url": url,
                "status": "runtime_enrichment_codec_collision",
                "fields": overlap,
            },
        )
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
    artifact_id = artifact_id_from_ref(payload.get("artifact_id"), db=db)
    for index, record in enumerate(out):
        record.setdefault("source_url", url)
        # The script may return its first-pass codec record, but the platform's
        # independently asserted extraction is authoritative. Remove every
        # declared codec-owned field before applying verified values so a
        # missing optional extraction cannot be filled by runtime code.
        for field in codec_owned_fields:
            record.pop(field, None)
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
        if can_project:
            out[index] = project_record_view(record, contract)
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
) -> dict[str, object] | None:
    if not isinstance(db, Session):
        raise TypeError("site AI codec capture validation requires a database Session")
    _capture, artifact_id, content_type = capture_artifact_ref(db, capture_kind=capture_kind, capture_id=capture_id)
    html = _decoded_artifact_html(
        db,
        artifact_id=artifact_id,
        content_type=content_type,
        capture_kind=capture_kind,
        capture_id=capture_id,
        url=url,
        package=package,
        artifact_storage_factory=artifact_storage_factory,
        required=True,
    )
    if html is None:
        return None
    payload = assert_extract(load_codec(Path(package.package_path), script_path=script_path), html).to_json()
    assert_codec_result(
        payload,
        url=url,
        package=package,
        capture={"capture_kind": capture_kind, "capture_id": capture_id, "artifact_id": artifact_id},
    )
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
    return _decoded_artifact_html(
        db,
        artifact_id=artifact_id,
        content_type=content_type,
        capture_kind=capture_kind,
        capture_id=capture_id,
        url=url,
        package=package,
        artifact_storage_factory=artifact_storage_factory,
        required=required,
    )


def _decoded_artifact_html(
    db: Session,
    *,
    artifact_id: int | None,
    content_type: str | None,
    capture_kind: str,
    capture_id: int,
    url: str,
    package: SiteAiPackage,
    artifact_storage_factory: Callable[[], Any],
    required: bool,
) -> str | None:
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
    artifact = _locked_active_row(db, Artifact, artifact_id)
    if artifact is None:
        raise SiteAiArtifactIntegrityError(
            "site AI codec capture points to a missing or inactive Artifact: "
            f"artifact_id={artifact_id}"
        )
    try:
        storage = artifact_storage_factory()
        raw = storage.get_bytes(artifact.storage_path)
    except Exception as exc:
        raise SiteAiArtifactIntegrityError(
            "site AI codec capture Artifact bytes are unavailable: "
            f"artifact_id={artifact_id}"
        ) from exc
    try:
        bytes_match = (
            isinstance(raw, bytes)
            and len(raw) == int(artifact.size_bytes)
            and xxhash.xxh3_128_hexdigest(raw)
            == str(artifact.content_hash).casefold()
        )
    except (TypeError, ValueError, OverflowError):
        bytes_match = False
    if not bytes_match:
        raise SiteAiArtifactIntegrityError(
            "site AI codec capture Artifact bytes failed integrity validation: "
            f"artifact_id={artifact_id}"
        )
    html, ok, error = _decode_with_charset_detection(
        raw,
        content_type=content_type or "text/html",
    )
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
        capture = _locked_active_row(db, GetCapture, capture_id)
        artifact_id = (
            getattr(capture, "artifact_id", None)
            if capture is not None
            else None
        )
        return capture, artifact_id, capture_content_type(db, capture)
    if capture_kind == "post":
        capture = _locked_active_row(db, PostCapture, capture_id)
        artifact_id = (
            getattr(capture, "response_artifact_id", None)
            if capture is not None
            else None
        )
        return capture, artifact_id, capture_content_type(db, capture)
    return None, None, None


def _locked_active_row(db: Session, model: type, row_id: int) -> object | None:
    """Keep capture provenance stable through the caller's root transaction."""

    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    if dialect == "sqlite":
        # SQLite ignores FOR UPDATE; entering its single-writer mode prevents
        # a concurrent soft-delete until the root transaction settles.
        db.execute(text("UPDATE artifacts SET id = id WHERE 0"))
    query = db.query(model).filter(
        model.id == row_id,
        model.is_deleted.is_(False),
    )
    if dialect != "sqlite":
        query = query.with_for_update(read=True)
    return query.one_or_none()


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
    evidence = {
        "url": url,
        "status": result.status,
        **drift_evidence([d.to_json() for d in result.drift], package_path=package.package_path),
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


def assert_codec_result(
    payload: dict[str, object],
    *,
    url: str,
    package: SiteAiPackage,
    capture: dict[str, object] | None = None,
) -> None:
    status = str(payload.get("status") or "")
    evidence = {
        "url": url,
        "package_id": package.id,
        "status": status,
        **drift_evidence(list(payload.get("drift") or []), package_path=package.package_path),
        "residual_breakdown": payload.get("residual_breakdown") or {},
        "quality": payload.get("quality") or {},
    }
    if capture:
        evidence["capture"] = capture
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


def artifact_exists(
    db: Session,
    ref: object,
    *,
    artifact_storage_factory: Callable[[], Any] | None = None,
) -> bool:
    """Prove that a reference names one active row and its exact bytes.

    A pack URI encodes physical coordinates, not an ``Artifact.id``. When a
    mapping supplies both forms, filtering by both identities makes a stale or
    forged pairing fail closed. Existence alone is insufficient: the referenced
    range must still have the row's declared size and xxh3-128 digest.
    """

    artifact = _artifact_row_from_ref(db, ref)
    if artifact is None:
        return False
    if artifact_storage_factory is None:
        from webarchiver.storage.factory import build_artifact_storage

        artifact_storage_factory = build_artifact_storage
    try:
        raw = artifact_storage_factory().get_bytes(artifact.storage_path)
    except Exception:
        return False
    return (
        isinstance(raw, bytes)
        and len(raw) == int(artifact.size_bytes)
        and xxhash.xxh3_128_hexdigest(raw) == str(artifact.content_hash).casefold()
    )


def artifact_id_from_ref(
    ref: object,
    *,
    db: Session | None = None,
) -> int | None:
    """Return an artifact primary key without mistaking a pack file id for it.

    Numeric-only references need no database lookup. Pack coordinates (alone
    or paired with an id) require ``db`` so they can be resolved against one
    active Artifact row.
    """

    identity = artifact_reference_identity(ref)
    if identity is None:
        return None
    artifact_id, location = identity
    if location is None and artifact_id is not None:
        return artifact_id
    if db is None:
        return None
    artifact = _artifact_row_from_identity(
        db,
        artifact_id=artifact_id,
        location=location,
    )
    return int(artifact.id) if artifact is not None else None


def _artifact_row_from_ref(db: Session, ref: object) -> Artifact | None:
    identity = artifact_reference_identity(ref)
    if identity is None:
        return None
    artifact_id, location = identity
    return _artifact_row_from_identity(
        db,
        artifact_id=artifact_id,
        location=location,
    )


def _artifact_row_from_identity(
    db: Session,
    *,
    artifact_id: int | None,
    location: PackfileLocation | None,
) -> Artifact | None:
    query = db.query(Artifact).filter(Artifact.is_deleted.is_(False))
    if artifact_id is not None:
        query = query.filter(Artifact.id == artifact_id)
    if location is not None:
        query = query.filter(
            Artifact.file_id == location.file_id,
            Artifact.offset == location.offset,
            Artifact.size_bytes == location.size_bytes,
        )
    rows = query.limit(2).all()
    return rows[0] if len(rows) == 1 else None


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
    "drift_evidence",
    "records_with_codec_extraction",
]
