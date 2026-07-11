from __future__ import annotations

from typing import Any

from webarchiver.db.models import Artifact, ContentTypeCode, FullDomain, GetCapture, GetUrl
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.template_tree.tool import (
    assert_codec,
    induce_page_codec,
    merge_page_codecs,
    profile_codec_holes,
    render_codec_preview,
    scan_codec_relations,
)
from webarchiver.site_ai.round_trip_samples import is_html_content_type
from webarchiver.site_ai.tool_queries_support import _bounded_int, _required_int, _required_text


def _induce_page_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=2, maximum=30)
    samples = _apex_html_samples(context, limit)
    if len(samples) < 2:
        return {"status": "insufficient_samples", "sample_count": len(samples), "reason": "need_at_least_two_html_captures"}
    return induce_page_codec(samples)


def _assert_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    capture_id = _required_int(arguments.get("capture_id"), "capture_id")
    codec_html = _required_text(arguments.get("codec_html"), "codec_html")
    target = _capture_html(context, capture_id)
    if target is None:
        return {"status": "not_found", "capture_id": capture_id}
    return assert_codec(codec_html, target)


def _render_codec_preview(arguments: dict[str, object]) -> dict[str, object]:
    codec_html = _required_text(arguments.get("codec_html"), "codec_html")
    record = arguments.get("record")
    return render_codec_preview(codec_html, record if isinstance(record, dict) else None)


def _merge_page_codecs(arguments: dict[str, object]) -> dict[str, object]:
    codecs = arguments.get("codecs")
    form_names = arguments.get("form_names")
    if not isinstance(codecs, list) or not all(isinstance(item, str) and item.strip() for item in codecs):
        return {"status": "error", "error": "invalid_arguments", "message": "codecs must be a list of codec.html strings"}
    if not isinstance(form_names, list) or not all(isinstance(item, str) and item.strip() for item in form_names):
        return {"status": "error", "error": "invalid_arguments", "message": "form_names must be a list of form name strings"}
    return merge_page_codecs(codecs, form_names)


def _profile_codec_holes(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    codec_html, samples = _codec_and_samples(context, arguments)
    if not samples:
        return {"status": "insufficient_samples", "sample_count": 0}
    return profile_codec_holes(codec_html, samples)


def _scan_codec_relations(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    codec_html, samples = _codec_and_samples(context, arguments)
    if len(samples) < 2:
        return {"status": "insufficient_samples", "sample_count": len(samples), "reason": "relations_need_at_least_two_samples"}
    return scan_codec_relations(codec_html, samples)


def _codec_and_samples(context: Any, arguments: dict[str, object]) -> tuple[str, list[dict[str, str]]]:
    codec_html = _required_text(arguments.get("codec_html"), "codec_html")
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=2, maximum=30)
    return codec_html, _apex_html_samples(context, limit)


def _apex_html_samples(context: Any, limit: int) -> list[dict[str, str]]:
    if context.storage is None:
        return []
    rows = (
        context.db.query(GetCapture, GetUrl, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
            GetCapture.artifact_id.isnot(None),
        )
        .order_by(GetCapture.id.asc())
        .limit(max(limit * 3, limit))
        .all()
    )
    samples: list[dict[str, str]] = []
    for capture, url, content_type in rows:
        if not is_html_content_type(content_type or ""):
            continue
        html = _decoded_artifact(context, capture.artifact_id, content_type)
        if html is None:
            continue
        samples.append({"url": capture.final_url or url.original_url, "html": html})
        if len(samples) >= limit:
            break
    return samples


def _capture_html(context: Any, capture_id: int) -> str | None:
    row = (
        context.db.query(GetCapture, ContentTypeCode.name)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.id == capture_id,
            GetCapture.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if row is None:
        return None
    capture, content_type = row
    return _decoded_artifact(context, capture.artifact_id, content_type)


def _decoded_artifact(context: Any, artifact_id: int | None, content_type: str | None) -> str | None:
    if artifact_id is None or context.storage is None:
        return None
    artifact = context.db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
    if artifact is None:
        return None
    try:
        raw = context.storage.get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return None
    decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type or "text/html")
    return decoded if decoded_ok and decoded is not None else None

