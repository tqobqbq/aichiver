"""Archived HTML evidence used while authoring a site package."""

from __future__ import annotations

from typing import Any

from webarchiver.db.models import (
    FullDomain,
    GetCapture,
    GetUrl,
)
from webarchiver.replay import capture_lookup
from webarchiver.replay.capture_lookup import ReplaySelection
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
    bounded_limit = min(
        int(limit),
        capture_lookup.MAX_CAPTURE_SELECTION_BATCH_SIZE,
    )
    requested_ids = list(capture_ids) if capture_ids is not None else None
    if requested_ids is not None:
        selections = capture_lookup.capture_selections(
            context.db,
            capture_kind="get",
            capture_ids=requested_ids,
        )
        allowed_full_domains = _apex_full_domain_ids(context, selections)
        selections = [
            selection
            for selection in selections
            if int(selection.url.full_domain_id) in allowed_full_domains
        ]
    else:
        candidate_limit = min(
            max(bounded_limit * 3, bounded_limit),
            capture_lookup.MAX_CAPTURE_SELECTION_BATCH_SIZE,
        )
        candidate_ids = [
            int(capture_id)
            for (capture_id,) in (
                context.db.query(GetCapture.id)
                .join(GetUrl, GetUrl.id == GetCapture.url_id)
                .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
                .filter(
                    FullDomain.apex_domain_id == int(context.apex_domain_id),
                    GetCapture.http_status >= 200,
                    GetCapture.http_status < 300,
                )
                .order_by(GetCapture.id.asc())
                .limit(candidate_limit)
                .all()
            )
        ]
        selections = (
            capture_lookup.capture_selections(
                context.db,
                capture_kind="get",
                capture_ids=candidate_ids,
            )
            if candidate_ids
            else []
        )
        allowed_full_domains = _apex_full_domain_ids(context, selections)
        selections = [
            selection
            for selection in selections
            if int(selection.url.full_domain_id) in allowed_full_domains
        ]

    samples: list[dict[str, object]] = []
    for selection in selections:
        capture = selection.capture
        if not isinstance(capture.http_status, int) or not 200 <= capture.http_status < 300:
            continue
        if not _is_html_content_type(selection.response_content_type):
            continue
        html = _decode_html_bytes(
            capture_lookup.read_selection_bytes(selection),
            content_type=selection.response_content_type,
        )
        if html is None:
            continue
        samples.append(
            {
                "capture_id": int(capture.id),
                "url": capture.final_url_override or selection.original_url,
                "html": html,
            }
        )

    if requested_ids is None:
        return samples[:bounded_limit]
    by_id = {int(sample["capture_id"]): sample for sample in samples}
    return [
        by_id[capture_id]
        for capture_id in requested_ids
        if capture_id in by_id
    ][:bounded_limit]


def _apex_full_domain_ids(
    context: Any,
    selections: list[ReplaySelection],
) -> set[int]:
    full_domain_ids = {int(selection.url.full_domain_id) for selection in selections}
    if not full_domain_ids:
        return set()
    return {
        int(full_domain_id)
        for (full_domain_id,) in (
            context.db.query(FullDomain.id)
            .filter(
                FullDomain.id.in_(full_domain_ids),
                FullDomain.apex_domain_id == int(context.apex_domain_id),
            )
            .limit(capture_lookup.MAX_CAPTURE_SELECTION_BATCH_SIZE)
            .all()
        )
    }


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
    return _decode_html_bytes(raw, content_type=content_type)


def _decode_html_bytes(
    raw: bytes,
    *,
    content_type: object,
) -> str | None:
    decoded, ok, _error = _decode_with_charset_detection(
        raw,
        content_type=str(content_type or "text/html"),
    )
    return decoded if ok else None


__all__ = ["_apex_html_samples"]
