"""Archived HTML evidence used while authoring a site package."""

from __future__ import annotations

from typing import Any

from webarchiver.db.models import (
    Artifact,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
)
from webarchiver.replay.render_interpretation import _decode_with_charset_detection


_HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})


def _apex_html_samples(
    context: Any,
    limit: int,
    *,
    capture_ids: list[int] | None = None,
) -> list[dict[str, object]]:
    """Read successful archived HTML captures for the context's apex.

    Explicit capture selections retain caller order. Without a selection, the
    oldest matching captures are returned so repeated authoring runs see a
    stable evidence window.
    """

    if limit < 1 or getattr(context, "storage", None) is None:
        return []

    query = (
        context.db.query(GetCapture, GetUrl, Artifact, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(Artifact, Artifact.id == GetCapture.artifact_id)
        .outerjoin(
            ContentTypeCode,
            ContentTypeCode.id == GetCapture.content_type_code,
        )
        .filter(
            FullDomain.apex_domain_id == int(context.apex_domain_id),
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
            Artifact.is_deleted.is_(False),
        )
    )
    if capture_ids is not None:
        query = query.filter(GetCapture.id.in_(capture_ids))
    rows = (
        query.order_by(GetCapture.id.asc())
        .limit(
            len(capture_ids)
            if capture_ids is not None
            else max(limit * 3, limit)
        )
        .all()
    )

    samples: list[dict[str, object]] = []
    for capture, url, artifact, content_type in rows:
        if not _is_html_content_type(content_type):
            continue
        html = _decode_html_artifact(
            context.storage,
            storage_path=artifact.storage_path,
            content_type=content_type,
        )
        if html is None:
            continue
        samples.append(
            {
                "capture_id": int(capture.id),
                "url": capture.final_url_override or url.original_url,
                "html": html,
            }
        )

    if capture_ids is None:
        return samples[:limit]
    by_id = {int(sample["capture_id"]): sample for sample in samples}
    return [
        by_id[capture_id]
        for capture_id in capture_ids
        if capture_id in by_id
    ][:limit]


def _is_html_content_type(content_type: object) -> bool:
    media_type = str(content_type or "").partition(";")[0].strip().casefold()
    return media_type in _HTML_CONTENT_TYPES


def _decode_html_artifact(
    storage: Any,
    *,
    storage_path: str,
    content_type: object,
) -> str | None:
    try:
        raw = storage.get_bytes(storage_path)
    except FileNotFoundError:
        return None
    decoded, ok, _error = _decode_with_charset_detection(
        raw,
        content_type=str(content_type or "text/html"),
    )
    return decoded if ok else None


__all__ = ["_apex_html_samples"]
