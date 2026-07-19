from __future__ import annotations

from typing import Any

from webarchiver.db.models import Artifact, ContentTypeCode, FullDomain, GetCapture, GetUrl
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.review_assets import read_global_assets, read_package_assets
from webarchiver.site_ai.tool_queries_support import _bounded_int, _required_int


def _query_apex_urls(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=25, minimum=1, maximum=100)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = (
        context.db.query(GetUrl)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, GetUrl.is_deleted.is_(False))
        .order_by(GetUrl.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    total = (
        context.db.query(GetUrl)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, GetUrl.is_deleted.is_(False))
        .count()
    )
    return {
        "status": "ok",
        "items": [
            {
                "url_id": row.id,
                "url": row.original_url,
                "last_http_status": row.last_http_status,
                "last_error_kind": row.last_error_kind,
                "consecutive_failures": row.consecutive_failures,
                "has_success": row.last_success_at is not None,
            }
            for row in rows
        ],
        "limit": limit,
        "offset": offset,
        "total": total,
    }


def _count_apex_evidence(context: Any) -> dict[str, object]:
    url_count = (
        context.db.query(GetUrl)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, GetUrl.is_deleted.is_(False))
        .count()
    )
    capture_count = (
        context.db.query(GetCapture)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, GetCapture.is_deleted.is_(False))
        .count()
    )
    successful_capture_count = (
        context.db.query(GetCapture)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
        )
        .count()
    )
    return {
        "status": "ok",
        "apex_hostname": context.apex_hostname,
        "url_count": url_count,
        "capture_count": capture_count,
        "successful_capture_count": successful_capture_count,
    }


def _query_captures(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=1, maximum=50)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = (
        context.db.query(GetCapture, GetUrl, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "status": "ok",
        "items": [
            {
                "capture_id": capture.id,
                "url": capture.final_url or url.original_url,
                "http_status": capture.http_status,
                "content_type": content_type,
                "has_artifact": capture.artifact_id is not None,
            }
            for capture, url, content_type in rows
        ],
        "limit": limit,
        "offset": offset,
    }


def _query_artifacts(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=1, maximum=50)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = (
        context.db.query(GetCapture, GetUrl, Artifact)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(Artifact, Artifact.id == GetCapture.artifact_id)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.is_deleted.is_(False),
            Artifact.is_deleted.is_(False),
        )
        .order_by(GetCapture.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "status": "ok",
        "items": [
            {
                "capture_kind": "get",
                "capture_id": capture.id,
                "url": capture.final_url or url.original_url,
                "artifact_id": artifact.id,
                "storage_path": artifact.storage_path,
                "size_bytes": artifact.size_bytes,
                "content_hash": artifact.content_hash,
            }
            for capture, url, artifact in rows
        ],
        "limit": limit,
        "offset": offset,
    }


def _fetch_capture_summary(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    capture_id = _required_int(arguments.get("capture_id"), "capture_id")
    row = (
        context.db.query(GetCapture, GetUrl, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.id == capture_id,
            GetCapture.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if row is None:
        return {"status": "not_found", "capture_id": capture_id}
    capture, url, content_type = row
    summary: dict[str, object] = {
        "status": "ok",
        "capture_id": capture.id,
        "url": capture.final_url or url.original_url,
        "http_status": capture.http_status,
        "content_type": content_type,
    }
    if capture.artifact_id is None or context.storage is None:
        summary["artifact_summary"] = {"available": False}
        return summary
    artifact = context.db.query(Artifact).filter(Artifact.id == capture.artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
    if artifact is None:
        summary["artifact_summary"] = {"available": False}
        return summary
    raw = context.storage.get_bytes(artifact.storage_path)
    decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type or "text/html")
    text = decoded if decoded_ok and decoded is not None else ""
    summary["artifact_summary"] = {
        "available": True,
        "size_bytes": len(raw),
        "text_chars": len(text),
        "preview": " ".join(text.split())[:1000],
    }
    return summary


def _read_notes(context: Any) -> dict[str, object]:
    local_assets = read_package_assets(context.package_path) if context.package_path else {}
    return {"status": "ok", "global_assets": read_global_assets(), "local_assets": local_assets, "package_path": context.package_path}


def _update_notes(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Replace the persistent cross-site global notes (bounded, full-replacement)."""
    import hashlib

    from webarchiver.site_ai.review_assets import write_global_asset

    _ = context
    content = arguments.get("content")
    if not isinstance(content, str) or not content.strip():
        return {"status": "error", "error": "content_required"}
    encoded = content.encode("utf-8")
    if len(encoded) > 4000:
        return {
            "status": "error",
            "error": "content_too_large",
            "bytes": len(encoded),
            "max_bytes": 4000,
        }
    path = write_global_asset("global_notes", content)
    return {
        "status": "ok",
        "asset": "global_notes",
        "path": path,
        "bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }
