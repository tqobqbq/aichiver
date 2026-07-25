"""Generic provenance checks for live-check source captures.

The package author may cite page captures together with deterministic runtime
evidence (for example an API response or a stored media binary).  Page captures
must be routable by the declared crawler.  Successful non-HTML captures may be
auxiliary evidence only when the check declares a runtime/media contract.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit

from webarchiver.capture.base import is_html_content_type


_PLATFORM_RECORD_FIELDS = frozenset(
    {
        "source_url",
        "source_capture_id",
        "crawl_time",
        "form",
        "artifact_refs",
        "_codec_quality",
    }
)
_STRUCTURED_API_CONTENT_TYPES = frozenset(
    {
        "application/json",
        "application/ndjson",
        "application/x-ndjson",
        "application/xml",
        "text/json",
        "text/xml",
    }
)
_MEDIA_APPLICATION_CONTENT_TYPES = frozenset(
    {
        "application/font-sfnt",
        "application/font-woff",
        "application/font-woff2",
        "application/ogg",
        "application/pdf",
        "application/vnd.ms-fontobject",
        "application/x-font-opentype",
        "application/x-font-truetype",
        "application/x-font-ttf",
        "application/x-font-woff",
    }
)


def _capture_succeeded(capture: Any) -> bool:
    status = str(getattr(capture, "status", "") or "").casefold()
    if "." in status:
        status = status.rsplit(".", 1)[-1]
    http_status = getattr(capture, "http_status", None)
    artifact_id = getattr(capture, "artifact_id", None)
    return (
        not bool(getattr(capture, "is_deleted", False))
        and status == "completed"
        and isinstance(http_status, int)
        and 200 <= http_status < 300
        and isinstance(artifact_id, int)
        and not isinstance(artifact_id, bool)
        and artifact_id > 0
    )


def _absolute_url(value: object) -> bool:
    try:
        parsed = urlsplit(str(value or ""))
    except ValueError:
        return False
    return parsed.scheme.casefold() in {"http", "https"} and bool(parsed.netloc)


def _urls_equivalent(left: object, right: object) -> bool:
    """Compare capture/check URLs without letting fragments or query order hide a mismatch."""

    try:
        a = urlsplit(str(left or ""))
        b = urlsplit(str(right or ""))
    except ValueError:
        return False
    if (
        a.scheme.casefold() != b.scheme.casefold()
        or a.netloc.casefold() != b.netloc.casefold()
        or a.path.rstrip("/") != b.path.rstrip("/")
    ):
        return False
    return urlencode(sorted(parse_qsl(a.query, keep_blank_values=True))) == urlencode(
        sorted(parse_qsl(b.query, keep_blank_values=True))
    )


def _row_url(capture: Any, url_row: Any) -> str:
    return str(
        getattr(capture, "final_url", None)
        or getattr(url_row, "original_url", None)
        or ""
    ).strip()


def _content_type_essence(value: object) -> str:
    return str(value or "").split(";", 1)[0].strip().casefold()


def _is_structured_api_content_type(essence: str) -> bool:
    return essence in _STRUCTURED_API_CONTENT_TYPES or essence.endswith(
        ("+json", "+xml")
    )


def _is_media_content_type(essence: str) -> bool:
    return essence.startswith(("image/", "audio/", "video/", "font/")) or (
        essence in _MEDIA_APPLICATION_CONTENT_TYPES
    )


def _auxiliary_declared(
    check: Any,
    *,
    content_type: object,
    runtime_enrichment_fields: Iterable[str],
) -> bool:
    """Return whether the check contract explains this non-HTML response."""
    essence = _content_type_essence(content_type)
    if not essence:
        return False
    media_declared = bool(getattr(check, "media_fields", ()))
    runtime_declared = any(
        field
        and field.casefold() not in _PLATFORM_RECORD_FIELDS
        and not field.startswith("_")
        for field in (str(item).strip() for item in runtime_enrichment_fields)
    )
    if _is_media_content_type(essence):
        return media_declared
    return runtime_declared and _is_structured_api_content_type(essence)


def validate_source_capture_provenance(
    db: Any,
    *,
    checks: Sequence[Any],
    apex_domain_id: int,
    route_url: Callable[[str], object],
    capture_rows: Callable[..., list[tuple[Any, Any, int | None, str | None]]],
    runtime_enrichment_fields_by_crawler: Mapping[str, Iterable[str]] | None = None,
) -> dict[str, object]:
    """Validate source captures and classify page versus auxiliary evidence.

    ``capture_rows`` is injected so production callers can use their existing
    SQL query helper while unit tests can provide simple rows.  Every declared
    id must resolve and succeed.  At least one successful same-apex HTML capture
    must route to the check's crawler.  Successful same-apex non-HTML captures
    are auxiliary only when their content type is explained by the check's
    media fields or supplied runtime-enrichment fields; they intentionally
    bypass page routing because CDN/API URLs often use a different host.
    """
    rows = capture_rows(
        db,
        capture_ids={
            int(capture_id)
            for check in checks
            for capture_id in getattr(check, "source_capture_ids", ())
        },
    )
    by_id = {int(row[0].id): row for row in rows}
    check_rows: list[dict[str, object]] = []
    issues: list[str] = []
    expected_apex = int(apex_domain_id)
    runtime_fields = runtime_enrichment_fields_by_crawler or {}
    for check in checks:
        url = str(getattr(check, "url", ""))
        crawler = str(getattr(check, "crawler", ""))
        declared_runtime_fields = runtime_fields.get(crawler, ())
        primary: list[dict[str, object]] = []
        auxiliary: list[dict[str, object]] = []
        invalid: list[dict[str, object]] = []
        for raw_id in getattr(check, "source_capture_ids", ()):
            capture_id = int(raw_id)
            row = by_id.get(capture_id)
            if row is None:
                issue = f"{url}:source_capture_missing={capture_id}"
                issues.append(issue)
                invalid.append({"capture_id": capture_id, "reason": "missing"})
                continue
            capture, url_row, row_apex, content_type = row
            source_url = _row_url(capture, url_row)
            base = {
                "capture_id": capture_id,
                "url": source_url,
                "content_type": content_type,
            }
            if row_apex is None or int(row_apex) != expected_apex:
                issues.append(f"{url}:source_capture_wrong_apex={capture_id}")
                invalid.append({**base, "reason": "wrong_apex"})
                continue
            if not _capture_succeeded(capture):
                issues.append(f"{url}:source_capture_unusable={capture_id}")
                invalid.append({**base, "reason": "unusable"})
                continue
            if not _absolute_url(source_url):
                issues.append(f"{url}:source_capture_invalid_url={capture_id}")
                invalid.append({**base, "reason": "invalid_url"})
                continue
            if is_html_content_type(content_type):
                try:
                    routed = route_url(source_url)
                except Exception:
                    routed = None
                if routed != crawler:
                    issues.append(f"{url}:source_capture_route_mismatch={capture_id}")
                    invalid.append({**base, "reason": "route_mismatch", "routed": routed})
                    continue
                primary.append(
                    {
                        **base,
                        "routed": routed,
                        "url_matches_check": _urls_equivalent(source_url, url),
                    }
                )
            elif _auxiliary_declared(
                check,
                content_type=content_type,
                runtime_enrichment_fields=declared_runtime_fields,
            ):
                auxiliary.append({**base, "auxiliary": True})
            else:
                reason = (
                    "unknown_content_type"
                    if not _content_type_essence(content_type)
                    else "auxiliary_not_declared"
                )
                issues.append(f"{url}:source_capture_{reason}={capture_id}")
                invalid.append({**base, "reason": reason})
        if not primary:
            issues.append(f"{url}:source_capture_no_primary_page")
        elif not any(item.get("url_matches_check") is True for item in primary):
            issues.append(f"{url}:source_capture_url_mismatch")
        check_rows.append(
            {
                "url": url,
                "crawler": crawler,
                "primary": primary,
                "auxiliary": auxiliary,
                "invalid": invalid,
                "passed": bool(primary) and not invalid,
            }
        )
    return {
        "profile": "webarchiver-source-capture-provenance-v1",
        "checks": check_rows,
        "issues": sorted(set(issues)),
        "passed": bool(check_rows) and not issues,
    }


__all__ = ["validate_source_capture_provenance"]
