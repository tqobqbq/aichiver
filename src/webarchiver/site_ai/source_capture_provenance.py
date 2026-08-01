"""Generic provenance checks for live-check source captures.

The package author may cite page captures together with deterministic runtime
evidence (for example an API response or a stored media binary).  Page captures
must be routable by the declared crawler.  Successful non-HTML captures may be
auxiliary evidence only when the check declares a runtime/media contract.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit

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
DEFAULT_MAX_CHECKS = 64
DEFAULT_MAX_CAPTURE_IDS = 1024
DEFAULT_MAX_CAPTURE_IDS_PER_CHECK = 128
DEFAULT_MAX_ISSUES = 2048
_UNRESERVED_URL_ASCII = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)


def _capture_artifact_id(capture: Any) -> int | None:
    """Return the response artifact for either GET or POST capture rows."""

    for field in ("artifact_id", "response_artifact_id"):
        value = getattr(capture, field, None)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return int(value)
    return None


def _capture_kind(capture: Any) -> str:
    return "post" if hasattr(capture, "response_artifact_id") else "get"


def _capture_succeeded(capture: Any) -> bool:
    status = str(getattr(capture, "status", "") or "").casefold()
    if "." in status:
        status = status.rsplit(".", 1)[-1]
    http_status = getattr(capture, "http_status", None)
    artifact_id = _capture_artifact_id(capture)
    return (
        not bool(getattr(capture, "is_deleted", False))
        and status == "completed"
        and isinstance(http_status, int)
        and not isinstance(http_status, bool)
        and 200 <= http_status < 300
        and artifact_id is not None
    )


def _host_recorded_live_get(
    capture: Any,
    *,
    capture_id: int,
    live_capture_ids: set[int],
) -> bool:
    """Match the immutable shape produced by ``fetch_live_url``."""

    trigger_type = str(getattr(capture, "trigger_type", "") or "").casefold()
    if "." in trigger_type:
        trigger_type = trigger_type.rsplit(".", 1)[-1]
    script_id = getattr(capture, "script_id", None)
    return (
        capture_id in live_capture_ids
        and _capture_kind(capture) == "get"
        and isinstance(script_id, int)
        and not isinstance(script_id, bool)
        and script_id == 0
        and trigger_type == "manual"
    )


def _host_recorded_live_capture_ids(
    db: Any,
    *,
    apex_domain_id: int,
    declared_ids: set[int],
) -> set[int]:
    """Load only declared IDs from the target apex's host-owned live note."""

    from webarchiver.db.models import ApexDomain

    apex = (
        db.query(ApexDomain)
        .filter(
            ApexDomain.id == int(apex_domain_id),
            ApexDomain.is_deleted.is_(False),
        )
        .one_or_none()
    )
    raw_ids = (apex.notes_json or {}).get("site_ai_live_capture_ids", []) if apex else []
    return {
        int(item)
        for item in raw_ids
        if (
            isinstance(item, int)
            and not isinstance(item, bool)
            and int(item) in declared_ids
        )
    }


def _capture_failure_reason(capture: Any) -> str | None:
    if bool(getattr(capture, "is_deleted", False)):
        return "deleted"
    status = str(getattr(capture, "status", "") or "").casefold()
    if "." in status:
        status = status.rsplit(".", 1)[-1]
    if status != "completed":
        return "not_completed"
    http_status = getattr(capture, "http_status", None)
    if (
        not isinstance(http_status, int)
        or isinstance(http_status, bool)
        or not 200 <= http_status < 300
    ):
        return "http_not_successful"
    if _capture_artifact_id(capture) is None:
        return "artifact_missing"
    return None


def _absolute_url(value: object) -> bool:
    try:
        parsed = urlsplit(str(value or ""))
    except ValueError:
        return False
    return parsed.scheme.casefold() in {"http", "https"} and bool(parsed.netloc)


def _url_is_within_apex(value: object, apex_hostname: object) -> bool:
    try:
        hostname = urlsplit(str(value or "")).hostname
    except ValueError:
        return False
    if not hostname:
        return False
    try:
        host = hostname.casefold().rstrip(".").encode("idna").decode("ascii")
        apex = (
            str(apex_hostname or "")
            .casefold()
            .strip()
            .rstrip(".")
            .encode("idna")
            .decode("ascii")
        )
    except UnicodeError:
        return False
    return bool(apex) and (host == apex or host.endswith(f".{apex}"))


def _normalize_percent_encoded_path(value: str) -> str | None:
    """Normalize Unicode escapes without decoding reserved path delimiters."""

    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char != "%":
            out.append(char)
            index += 1
            continue
        encoded = bytearray()
        while (
            index + 2 < len(value)
            and value[index] == "%"
            and re.fullmatch(r"[0-9A-Fa-f]{2}", value[index + 1 : index + 3])
        ):
            encoded.append(int(value[index + 1 : index + 3], 16))
            index += 3
        if not encoded:
            return None
        try:
            decoded = bytes(encoded).decode("utf-8")
        except UnicodeDecodeError:
            out.extend(f"%{byte:02X}" for byte in encoded)
            continue
        for decoded_char in decoded:
            if decoded_char in _UNRESERVED_URL_ASCII or ord(decoded_char) > 127:
                out.append(decoded_char)
            else:
                out.extend(
                    f"%{byte:02X}" for byte in decoded_char.encode("utf-8")
                )
    return unicodedata.normalize("NFC", "".join(out))


def _canonical_url_identity(value: object) -> tuple[object, ...] | None:
    try:
        parsed = urlsplit(str(value or "").strip())
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.casefold()
    hostname = parsed.hostname
    if scheme not in {"http", "https"} or not hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        host = hostname.casefold().encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if (scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    path = _normalize_percent_encoded_path(parsed.path or "/")
    if path is None:
        return None
    path = path.rstrip("/") or "/"
    try:
        query = tuple(
            sorted(
                (
                    unicodedata.normalize("NFC", key),
                    unicodedata.normalize("NFC", item),
                )
                for key, item in parse_qsl(parsed.query, keep_blank_values=True)
            )
        )
    except ValueError:
        return None
    return scheme, host, port, path, query


def _urls_equivalent(left: object, right: object) -> bool:
    """Compare exact page identity across valid wire/Unicode spellings."""

    left_key = _canonical_url_identity(left)
    return left_key is not None and left_key == _canonical_url_identity(right)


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


def _auxiliary_reason(
    check: Any,
    *,
    content_type: object,
    runtime_enrichment_fields: Iterable[str],
) -> str | None:
    essence = _content_type_essence(content_type)
    if _is_media_content_type(essence) and bool(getattr(check, "media_fields", ())):
        return "declared_media"
    runtime_declared = any(
        field
        and field.casefold() not in _PLATFORM_RECORD_FIELDS
        and not field.startswith("_")
        for field in (str(item).strip() for item in runtime_enrichment_fields)
    )
    if runtime_declared and _is_structured_api_content_type(essence):
        return "runtime_enrichment"
    return None


def capture_evidence_rows(
    db: Any,
    *,
    capture_ids: Iterable[int],
) -> list[tuple[Any, ...]]:
    """Resolve bounded GET and POST capture evidence from the platform DB.

    GET and POST ids occupy separate tables.  Returning both rows intentionally
    makes an id collision ambiguous because the current live-check declaration
    does not carry a capture kind and therefore cannot select one safely.
    """

    from webarchiver.db.models import (
        ApexDomain,
        ContentTypeCode,
        FullDomain,
        GetCapture,
        GetUrl,
        PostCapture,
        PostUrl,
    )

    wanted = sorted(
        {
            int(item)
            for item in capture_ids
            if isinstance(item, int) and not isinstance(item, bool) and item > 0
        }
    )
    if not wanted:
        return []

    rows: list[tuple[Any, ...]] = []
    get_rows = (
        db.query(
            GetCapture,
            GetUrl,
            FullDomain.apex_domain_id,
            ContentTypeCode.name,
            ApexDomain.apex_hostname,
        )
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(GetCapture.id.in_(wanted))
        .all()
    )
    post_rows = (
        db.query(
            PostCapture,
            PostUrl,
            FullDomain.apex_domain_id,
            ContentTypeCode.name,
            ApexDomain.apex_hostname,
        )
        .join(PostUrl, PostUrl.id == PostCapture.url_id)
        .join(FullDomain, FullDomain.id == PostUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == PostCapture.content_type_code)
        .filter(PostCapture.id.in_(wanted))
        .all()
    )
    for row in (*get_rows, *post_rows):
        rows.append(
            (
                row[0],
                row[1],
                int(row[2]) if isinstance(row[2], int) else None,
                str(row[3]) if row[3] else None,
                str(row[4]) if row[4] else None,
            )
        )
    return rows


def validate_source_capture_provenance(
    db: Any,
    *,
    checks: Sequence[Any],
    apex_domain_id: int,
    route_url: Callable[[str], object],
    capture_rows: Callable[..., list[tuple[Any, ...]]] = capture_evidence_rows,
    runtime_enrichment_fields_by_crawler: Mapping[str, Iterable[str]] | None = None,
    host_recorded_live_capture_ids: Iterable[int] | None = None,
    max_checks: int = DEFAULT_MAX_CHECKS,
    max_capture_ids: int = DEFAULT_MAX_CAPTURE_IDS,
    max_capture_ids_per_check: int = DEFAULT_MAX_CAPTURE_IDS_PER_CHECK,
    max_issues: int = DEFAULT_MAX_ISSUES,
) -> dict[str, object]:
    """Validate source captures and classify page versus auxiliary evidence.

    ``capture_rows`` is injected so production callers can use their existing
    SQL query helper while unit tests can provide simple rows.  Every declared
    id must resolve and succeed.  At least one successful same-apex HTML capture
    must route to the check's crawler.  Successful non-HTML captures are
    auxiliary only when their content type is explained by the check's media
    fields or supplied runtime-enrichment fields.  A cross-apex auxiliary must
    additionally be a manual GET created and recorded for this apex by the
    current live-exploration host; arbitrary foreign captures remain invalid.
    """
    bounds = {
        "max_checks": int(max_checks),
        "max_capture_ids": int(max_capture_ids),
        "max_capture_ids_per_check": int(max_capture_ids_per_check),
        "max_issues": int(max_issues),
    }
    if any(value <= 0 for value in bounds.values()):
        raise ValueError("source-capture provenance bounds must be positive")
    selected_checks = list(checks[: int(max_checks)])
    limit_issues: list[str] = []
    if len(checks) > int(max_checks):
        limit_issues.append(
            f"source_capture_check_limit_exceeded={len(checks)}>{int(max_checks)}"
        )
    declared_ids_ordered: list[int] = []
    for check in selected_checks:
        raw_ids = getattr(check, "source_capture_ids", ())
        for capture_id in raw_ids[: int(max_capture_ids_per_check)]:
            if (
                isinstance(capture_id, int)
                and not isinstance(capture_id, bool)
                and capture_id > 0
                and int(capture_id) not in declared_ids_ordered
            ):
                declared_ids_ordered.append(int(capture_id))
    if len(declared_ids_ordered) > int(max_capture_ids):
        limit_issues.append(
            "source_capture_id_limit_exceeded="
            f"{len(declared_ids_ordered)}>{int(max_capture_ids)}"
        )
        declared_ids_ordered = declared_ids_ordered[: int(max_capture_ids)]
    declared_ids = set(declared_ids_ordered)
    rows = capture_rows(
        db,
        capture_ids=declared_ids,
    )
    row_limit = int(max_capture_ids) * 2
    if len(rows) > row_limit:
        limit_issues.append(
            f"source_capture_row_limit_exceeded={len(rows)}>{row_limit}"
        )
        rows = rows[:row_limit]
    rows_by_id: dict[int, list[tuple[Any, ...]]] = {}
    for row in rows:
        capture_id = getattr(row[0], "id", None)
        if isinstance(capture_id, int) and not isinstance(capture_id, bool):
            rows_by_id.setdefault(int(capture_id), []).append(row)
    check_rows: list[dict[str, object]] = []
    issues: list[str] = list(limit_issues)
    expected_apex = int(apex_domain_id)
    supplied_live_ids = (
        {
            int(item)
            for item in host_recorded_live_capture_ids
            if (
                isinstance(item, int)
                and not isinstance(item, bool)
                and int(item) in declared_ids
            )
        }
        if host_recorded_live_capture_ids is not None
        else None
    )
    resolved_live_ids: set[int] | None = supplied_live_ids
    runtime_fields = runtime_enrichment_fields_by_crawler or {}
    for check in selected_checks:
        url = str(getattr(check, "url", ""))
        crawler = str(getattr(check, "crawler", ""))
        raw_runtime_fields = runtime_fields.get(crawler, ())
        if isinstance(raw_runtime_fields, str):
            raw_runtime_fields = (raw_runtime_fields,)
        declared_runtime_fields = tuple(
            dict.fromkeys(
                str(item).strip()
                for item in raw_runtime_fields
                if str(item).strip()
            )
        )
        primary: list[dict[str, object]] = []
        auxiliary: list[dict[str, object]] = []
        invalid: list[dict[str, object]] = []
        check_issues: list[str] = []
        normalized_declared_ids: list[int] = []
        raw_declared_ids = getattr(check, "source_capture_ids", ())
        if len(raw_declared_ids) > int(max_capture_ids_per_check):
            issue = (
                f"{url}:source_capture_id_limit_exceeded="
                f"{len(raw_declared_ids)}>{int(max_capture_ids_per_check)}"
            )
            issues.append(issue)
            check_issues.append("capture_id_limit_exceeded")
        for raw_id in raw_declared_ids[: int(max_capture_ids_per_check)]:
            if (
                not isinstance(raw_id, int)
                or isinstance(raw_id, bool)
                or raw_id <= 0
            ):
                issue = f"{url}:source_capture_invalid_id"
                issues.append(issue)
                check_issues.append("invalid_id")
                invalid.append({"capture_id": None, "reason": "invalid_id"})
                continue
            capture_id = int(raw_id)
            normalized_declared_ids.append(capture_id)
            if capture_id not in declared_ids:
                check_issues.append("global_capture_id_limit_exceeded")
                continue
            matching_rows = rows_by_id.get(capture_id, [])
            if not matching_rows:
                issue = f"{url}:source_capture_missing={capture_id}"
                issues.append(issue)
                check_issues.append("missing")
                invalid.append({"capture_id": capture_id, "reason": "missing"})
                continue
            if len(matching_rows) != 1:
                issue = f"{url}:source_capture_ambiguous={capture_id}"
                issues.append(issue)
                check_issues.append("ambiguous")
                invalid.append({"capture_id": capture_id, "reason": "ambiguous"})
                continue
            row = matching_rows[0]
            capture, url_row, row_apex, content_type = row[:4]
            row_apex_hostname = row[4] if len(row) > 4 else None
            source_url = _row_url(capture, url_row)
            base = {
                "capture_id": capture_id,
                "capture_kind": _capture_kind(capture),
                "artifact_id": _capture_artifact_id(capture),
                "url": source_url,
                "content_type": content_type,
            }
            if not isinstance(row_apex, int) or isinstance(row_apex, bool):
                issues.append(f"{url}:source_capture_wrong_apex={capture_id}")
                check_issues.append("wrong_apex")
                invalid.append({**base, "reason": "wrong_apex"})
                continue
            if not _capture_succeeded(capture):
                issues.append(f"{url}:source_capture_unusable={capture_id}")
                failure_reason = _capture_failure_reason(capture) or "unusable"
                check_issues.append(failure_reason)
                invalid.append(
                    {
                        **base,
                        "reason": "unusable",
                        "failure_reason": failure_reason,
                    }
                )
                continue
            if not _absolute_url(source_url):
                issues.append(f"{url}:source_capture_invalid_url={capture_id}")
                check_issues.append("invalid_url")
                invalid.append({**base, "reason": "invalid_url"})
                continue
            if row_apex_hostname is not None and not _url_is_within_apex(
                source_url,
                row_apex_hostname,
            ):
                issues.append(
                    f"{url}:source_capture_redirected_outside_apex={capture_id}"
                )
                check_issues.append("redirected_outside_apex")
                invalid.append({**base, "reason": "redirected_outside_apex"})
                continue
            same_target_apex = row_apex == expected_apex
            if is_html_content_type(content_type):
                if not same_target_apex:
                    issues.append(f"{url}:source_capture_wrong_apex={capture_id}")
                    check_issues.append("wrong_apex")
                    invalid.append({**base, "reason": "wrong_apex"})
                    continue
                try:
                    routed = route_url(source_url)
                except Exception:
                    routed = None
                if routed != crawler:
                    issues.append(f"{url}:source_capture_route_mismatch={capture_id}")
                    check_issues.append("route_mismatch")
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
                if not same_target_apex:
                    if row_apex_hostname is None:
                        issues.append(f"{url}:source_capture_wrong_apex={capture_id}")
                        check_issues.append("wrong_apex")
                        invalid.append({**base, "reason": "wrong_apex"})
                        continue
                    if resolved_live_ids is None:
                        resolved_live_ids = _host_recorded_live_capture_ids(
                            db,
                            apex_domain_id=expected_apex,
                            declared_ids=declared_ids,
                        )
                    if not _host_recorded_live_get(
                        capture,
                        capture_id=capture_id,
                        live_capture_ids=resolved_live_ids,
                    ):
                        issues.append(f"{url}:source_capture_wrong_apex={capture_id}")
                        check_issues.append("wrong_apex")
                        invalid.append({**base, "reason": "wrong_apex"})
                        continue
                auxiliary.append(
                    {
                        **base,
                        "auxiliary": True,
                        "ownership": (
                            "target_apex" if same_target_apex else "host_recorded_live"
                        ),
                        "declaration": _auxiliary_reason(
                            check,
                            content_type=content_type,
                            runtime_enrichment_fields=declared_runtime_fields,
                        ),
                    }
                )
            else:
                reason = (
                    "unknown_content_type"
                    if not _content_type_essence(content_type)
                    else "auxiliary_not_declared"
                )
                issues.append(f"{url}:source_capture_{reason}={capture_id}")
                check_issues.append(reason)
                invalid.append({**base, "reason": reason})
        exact_primary = sum(
            item.get("url_matches_check") is True for item in primary
        )
        if not primary:
            issues.append(f"{url}:source_capture_no_primary_page")
            check_issues.append("no_primary_page")
        elif exact_primary == 0:
            issues.append(f"{url}:source_capture_url_mismatch")
            check_issues.append("url_mismatch")
        passed = bool(primary) and exact_primary > 0 and not invalid and not check_issues
        check_rows.append(
            {
                "url": url,
                "crawler": crawler,
                "declared_capture_ids": normalized_declared_ids,
                "runtime_enrichment_fields": list(declared_runtime_fields),
                "primary": primary,
                "auxiliary": auxiliary,
                "invalid": invalid,
                "issues": list(dict.fromkeys(check_issues)),
                "counts": {
                    "declared": len(raw_declared_ids),
                    "primary": len(primary),
                    "exact_primary": exact_primary,
                    "auxiliary": len(auxiliary),
                    "invalid": len(invalid),
                },
                "passed": passed,
            }
        )
    reason_counts: dict[str, int] = {}
    for check_row in check_rows:
        for reason in check_row["issues"]:
            reason_counts[str(reason)] = reason_counts.get(str(reason), 0) + 1
    unique_issues = sorted(set(issues))
    returned_issues = unique_issues[: int(max_issues)]
    return {
        "profile": "webarchiver-source-capture-provenance-v1",
        "result_schema_version": 2,
        "checks": check_rows,
        "issues": returned_issues,
        "issue_count": len(unique_issues),
        "issues_omitted": max(0, len(unique_issues) - len(returned_issues)),
        "counts": {
            "check_count": len(check_rows),
            "declared_capture_count": sum(
                int(check_row["counts"]["declared"]) for check_row in check_rows
            ),
            "primary_capture_count": sum(
                int(check_row["counts"]["primary"]) for check_row in check_rows
            ),
            "auxiliary_capture_count": sum(
                int(check_row["counts"]["auxiliary"]) for check_row in check_rows
            ),
            "invalid_capture_count": sum(
                int(check_row["counts"]["invalid"]) for check_row in check_rows
            ),
        },
        "reason_counts": dict(sorted(reason_counts.items())),
        "bounds": bounds,
        "passed": bool(check_rows)
        and len(checks) == len(check_rows)
        and not unique_issues,
    }


__all__ = ["capture_evidence_rows", "validate_source_capture_provenance"]
