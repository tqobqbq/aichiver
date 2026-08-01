"""Bounded, site-independent validation for record media artifacts."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, urlsplit


DEFAULT_PREFIX_BYTES = 4096
MAX_PREFIX_BYTES = 16_384
DEFAULT_MAX_RECORDS = 128
DEFAULT_MAX_MEDIA_FIELDS = 32
DEFAULT_MAX_ITEMS_PER_FIELD = 256
DEFAULT_MAX_TOTAL_ITEMS = 4096
DEFAULT_MAX_ISSUES = 2048


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return int(value)
    return None


def _expected_positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.isascii() and text.isdigit() and int(text) > 0:
            return int(text)
    return None


def _lookup(value: Mapping[str, object], path: str) -> object:
    if path in value:
        return value[path]
    current: object = value
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _present(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (Mapping, list, tuple, set)):
        return bool(value)
    return True


def _normalized_group(value: object) -> str:
    text = unicodedata.normalize("NFC", str(value or "").strip().casefold())
    text = re.sub(r"[.\s-]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    for suffix in (
        "_response_artifact_ids",
        "_response_artifact_id",
        "_artifact_ids",
        "_artifact_id",
        "_capture_ids",
        "_capture_id",
        "_content_types",
        "_content_type",
        "_mime_types",
        "_mime_type",
        "_media_urls",
        "_media_url",
        "_urls",
        "_url",
        "_hrefs",
        "_href",
    ):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip("_")
            break
    text = re.sub(r"_\d+$", "", text).strip("_")
    return text or "__default__"


def _field_kind(field: str) -> str:
    normalized = re.sub(r"[.\s-]+", "_", str(field).strip().casefold())
    if normalized.endswith(("artifact_id", "artifact_ids")):
        return "artifact"
    if normalized.endswith(("capture_id", "capture_ids")):
        return "capture"
    if normalized.endswith(
        ("content_type", "content_types", "mime", "mimes", "mime_type", "mime_types")
    ):
        return "content_type"
    if normalized.endswith(("url", "urls", "href", "hrefs")):
        return "url"
    return "value"


def _canonical_url(value: object) -> tuple[object, ...] | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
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
    try:
        query = tuple(parse_qsl(parsed.query, keep_blank_values=True))
    except ValueError:
        return None
    return scheme, host, port, parsed.path or "/", query


def _url_fingerprint(value: object) -> str | None:
    key = _canonical_url(value)
    if key is None:
        return None
    return hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:16]


def _direct_urls(value: Mapping[str, object]) -> list[str]:
    urls: list[str] = []
    for key in ("url", "media_url", "href", "source_url"):
        item = value.get(key)
        if isinstance(item, str) and _canonical_url(item) is not None and item not in urls:
            urls.append(item.strip())
    for key in ("urls", "media_urls", "hrefs", "source_urls"):
        items = value.get(key)
        if isinstance(items, (list, tuple, set)):
            for item in items:
                if isinstance(item, str) and _canonical_url(item) is not None and item not in urls:
                    urls.append(item.strip())
    return urls


def _declared_content_type(value: Mapping[str, object]) -> str | None:
    for key in ("content_type", "mime_type", "mime"):
        item = value.get(key)
        if isinstance(item, str) and item.strip():
            return item.strip()
    return None


def _reference_entries(value: object, *, group: str = "") -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []

    def visit(item: object, current_group: str) -> None:
        if isinstance(item, Mapping):
            if str(item.get("kind") or "") == "site_ai_useful_artifact":
                return
            artifact_id = _positive_int(
                item.get("artifact_id", item.get("response_artifact_id"))
            )
            capture_id = _positive_int(item.get("capture_id"))
            urls = _direct_urls(item)
            if artifact_id is not None or capture_id is not None:
                bases = urls or [None]
                for url in bases:
                    entry: dict[str, object] = {
                        "group": current_group or "__default__"
                    }
                    if artifact_id is not None:
                        entry["artifact_id"] = artifact_id
                    if capture_id is not None:
                        entry["capture_id"] = capture_id
                    if url is not None:
                        entry["url"] = url
                    content_type = _declared_content_type(item)
                    if content_type:
                        entry["content_type"] = content_type
                    entries.append(entry)
            ignored = {
                "artifact_id",
                "response_artifact_id",
                "capture_id",
                "url",
                "media_url",
                "href",
                "source_url",
                "urls",
                "media_urls",
                "hrefs",
                "source_urls",
                "content_type",
                "mime_type",
                "mime",
            }
            for key, child in item.items():
                if str(key) in ignored:
                    continue
                visit(child, current_group or _normalized_group(key))
        elif isinstance(item, (list, tuple, set)):
            for child in item:
                visit(child, current_group)

    visit(value, group)
    deduped: list[dict[str, object]] = []
    seen: set[tuple[object, ...]] = set()
    for entry in entries:
        key = (
            entry.get("artifact_id"),
            entry.get("capture_id"),
            _url_fingerprint(entry.get("url")),
            entry.get("group"),
            entry.get("content_type"),
        )
        if key not in seen:
            seen.add(key)
            deduped.append(entry)
    return deduped


def _field_claims(value: object, *, kind: str, group: str) -> list[dict[str, object]]:
    claims: list[dict[str, object]] = []

    def visit(item: object) -> None:
        if isinstance(item, Mapping):
            artifact_id = _positive_int(
                item.get("artifact_id", item.get("response_artifact_id"))
            )
            capture_id = _positive_int(item.get("capture_id"))
            urls = _direct_urls(item)
            content_type = _declared_content_type(item)
            if artifact_id is not None or capture_id is not None or urls:
                for url in urls or [None]:
                    claim: dict[str, object] = {"group": group, "kind": kind}
                    if artifact_id is not None:
                        claim["artifact_id"] = artifact_id
                    if capture_id is not None:
                        claim["capture_id"] = capture_id
                    if url is not None:
                        claim["url"] = url
                    if content_type:
                        claim["content_type"] = content_type
                    claims.append(claim)
                return
            for child in item.values():
                visit(child)
            return
        if isinstance(item, (list, tuple, set)):
            for child in item:
                visit(child)
            return
        if kind == "artifact":
            artifact_id = _positive_int(item)
            claims.append(
                {"group": group, "kind": kind, "artifact_id": artifact_id}
            )
            return
        if kind == "capture":
            capture_id = _positive_int(item)
            claims.append(
                {"group": group, "kind": kind, "capture_id": capture_id}
            )
            return
        if kind == "content_type":
            claims.append(
                {
                    "group": group,
                    "kind": kind,
                    "content_type": str(item).strip() if isinstance(item, str) else None,
                }
            )
            return
        if isinstance(item, str) and _canonical_url(item) is not None:
            claims.append({"group": group, "kind": kind, "url": item.strip()})
            return
        claims.append({"group": group, "kind": kind})

    visit(value)
    return claims


def _record_parts(row: object) -> tuple[Mapping[str, object], object, object]:
    if isinstance(row, Mapping):
        nested = row.get("record_json")
        record = nested if isinstance(nested, Mapping) else row
        refs = row.get("artifact_refs_json", record.get("artifact_refs"))
        identity = row.get("id", record.get("record_key"))
        return record, refs, identity
    nested = getattr(row, "record_json", None)
    record = nested if isinstance(nested, Mapping) else {}
    refs = getattr(row, "artifact_refs_json", None)
    identity = getattr(row, "id", None) or record.get("record_key")
    return record, refs, identity


def _default_artifact_for_id(db: Any, artifact_id: int) -> object | None:
    from webarchiver.db.models import Artifact

    getter = getattr(db, "get", None)
    artifact = getter(Artifact, int(artifact_id)) if callable(getter) else None
    if artifact is None:
        artifact = (
            db.query(Artifact)
            .filter(Artifact.id == int(artifact_id), Artifact.is_deleted.is_(False))
            .one_or_none()
        )
    if artifact is None or bool(getattr(artifact, "is_deleted", False)):
        return None
    return artifact


def _looks_like_html(prefix: bytes) -> bool:
    sample = prefix[:DEFAULT_PREFIX_BYTES].lstrip().lower()
    return any(
        marker in sample
        for marker in (b"<!doctype html", b"<html", b"<head", b"<body", b"<script")
    )


def _content_type_is_html(value: object) -> bool:
    essence = str(value or "").split(";", 1)[0].strip().casefold()
    return essence in {"text/html", "application/xhtml+xml"}


def validate_record_media_integrity(
    db: Any,
    *,
    records: Sequence[object],
    media_fields: Sequence[str],
    expected_media_count_field: str | None = None,
    stored_artifact_ids: Sequence[int],
    storage: Any,
    artifact_for_id: Callable[[Any, int], object | None] | None = None,
    prefix_bytes: int = DEFAULT_PREFIX_BYTES,
    max_records: int = DEFAULT_MAX_RECORDS,
    max_media_fields: int = DEFAULT_MAX_MEDIA_FIELDS,
    max_items_per_field: int = DEFAULT_MAX_ITEMS_PER_FIELD,
    max_total_items: int = DEFAULT_MAX_TOTAL_ITEMS,
    max_issues: int = DEFAULT_MAX_ISSUES,
) -> dict[str, object]:
    """Validate each declared media item against a current-run binary artifact.

    Artifact payloads are inspected only through ``get_bytes_prefix``.  A URL
    claim must bind to an artifact reference carrying the same URL, except for
    the unambiguous single-URL/single-reference case within one field group.
    Distinct URLs in one record may never share one physical artifact.
    """

    bounds = {
        "prefix_bytes": int(prefix_bytes),
        "max_records": int(max_records),
        "max_media_fields": int(max_media_fields),
        "max_items_per_field": int(max_items_per_field),
        "max_total_items": int(max_total_items),
        "max_issues": int(max_issues),
    }
    if not 1 <= int(prefix_bytes) <= MAX_PREFIX_BYTES:
        raise ValueError(f"prefix_bytes must be between 1 and {MAX_PREFIX_BYTES}")
    if any(int(value) <= 0 for key, value in bounds.items() if key != "prefix_bytes"):
        raise ValueError("media integrity bounds must be positive")
    fields = list(
        dict.fromkeys(
            str(field).strip() for field in media_fields if str(field).strip()
        )
    )
    expected_count_field = str(expected_media_count_field or "").strip() or None
    allowed_artifacts = {
        artifact_id
        for item in stored_artifact_ids
        if (artifact_id := _positive_int(item)) is not None
    }
    issue_rows: list[dict[str, object]] = []
    issue_count = 0

    def add_issue(code: str, **context: object) -> None:
        nonlocal issue_count
        issue_count += 1
        if len(issue_rows) < int(max_issues):
            issue_rows.append({"code": code, **context})

    if len(fields) > int(max_media_fields):
        add_issue(
            "media_field_limit_exceeded",
            declared=len(fields),
            limit=int(max_media_fields),
        )
        fields = fields[: int(max_media_fields)]
    selected_records = list(records[: int(max_records) + 1])
    if len(selected_records) > int(max_records):
        add_issue(
            "record_limit_exceeded",
            declared=len(records),
            limit=int(max_records),
        )
        selected_records = selected_records[: int(max_records)]

    loader = artifact_for_id or _default_artifact_for_id
    artifact_cache: dict[int, dict[str, object]] = {}

    def artifact_status(artifact_id: int) -> dict[str, object]:
        cached = artifact_cache.get(artifact_id)
        if cached is not None:
            return cached
        status: dict[str, object] = {
            "artifact_id": artifact_id,
            "current_run": artifact_id in allowed_artifacts,
            "exists": False,
            "prefix_bytes": 0,
            "nonempty": False,
            "html_like": False,
            "passed": False,
        }
        if artifact_id not in allowed_artifacts:
            artifact_cache[artifact_id] = status
            return status
        artifact = loader(db, artifact_id)
        if artifact is None:
            artifact_cache[artifact_id] = status
            return status
        status["exists"] = True
        path = getattr(artifact, "storage_path", None)
        reader = getattr(storage, "get_bytes_prefix", None)
        try:
            prefix = reader(path, int(prefix_bytes)) if callable(reader) else b""
        except (AttributeError, FileNotFoundError, OSError, TypeError, ValueError):
            prefix = b""
        if not isinstance(prefix, (bytes, bytearray, memoryview)):
            prefix = b""
        payload = bytes(prefix)[: int(prefix_bytes)]
        status["prefix_bytes"] = len(payload)
        status["nonempty"] = bool(payload)
        status["html_like"] = _looks_like_html(payload) if payload else False
        status["passed"] = bool(payload) and not bool(status["html_like"])
        artifact_cache[artifact_id] = status
        return status

    record_results: list[dict[str, object]] = []
    checked_items = 0
    checked_fields = 0
    for record_index, raw_record in enumerate(selected_records):
        record, refs, identity = _record_parts(raw_record)
        expected_count = (
            _expected_positive_int(_lookup(record, expected_count_field))
            if expected_count_field is not None
            else None
        )
        reference_entries = _reference_entries(refs or {})
        for field in fields:
            reference_entries.extend(
                _reference_entries(
                    _lookup(record, field),
                    group=_normalized_group(field),
                )
            )
        record_result: dict[str, object] = {
            "record_index": record_index,
            "record_identity": str(identity)[:160] if identity is not None else None,
            "fields": [],
            "duplicate_artifact_urls": [],
            "expected_media_count": expected_count,
            "passed": True,
        }
        if expected_count_field is not None and expected_count is None:
            record_result["passed"] = False
            add_issue(
                "expected_media_count_invalid",
                record_index=record_index,
                field=expected_count_field,
            )
        valid_url_artifacts: list[tuple[str, int]] = []
        item_results_for_url: list[dict[str, object]] = []
        for field in fields:
            checked_fields += 1
            value = _lookup(record, field)
            group = _normalized_group(field)
            kind = _field_kind(field)
            claims = _field_claims(value, kind=kind, group=group) if _present(value) else []
            claims_existed = bool(claims)
            observed_count = len(claims)
            claims_truncated = False
            if len(claims) > int(max_items_per_field):
                claims_truncated = True
                add_issue(
                    "media_item_limit_exceeded",
                    record_index=record_index,
                    field=field,
                    declared=len(claims),
                    limit=int(max_items_per_field),
                )
                claims = claims[: int(max_items_per_field)]
            remaining_items = max(0, int(max_total_items) - checked_items)
            if len(claims) > remaining_items:
                claims_truncated = True
                add_issue(
                    "total_media_item_limit_exceeded",
                    record_index=record_index,
                    field=field,
                    omitted=len(claims) - remaining_items,
                    limit=int(max_total_items),
                )
                claims = claims[:remaining_items]
            field_result: dict[str, object] = {
                "field": field,
                "kind": kind,
                "present": _present(value),
                "observed_count": observed_count,
                "items": [],
                "passed": not claims_truncated,
            }
            if expected_count is not None and observed_count != expected_count:
                field_result["passed"] = False
                add_issue(
                    "media_expected_count_mismatch",
                    record_index=record_index,
                    field=field,
                    expected=expected_count,
                    observed=observed_count,
                )
            if not claims:
                field_result["passed"] = False
                if not claims_existed:
                    add_issue("media_field_missing", record_index=record_index, field=field)
            group_refs = [
                entry
                for entry in reference_entries
                if str(entry.get("group")) in {group, "__default__"}
            ]
            group_url_claims = [claim for claim in claims if claim.get("url")]
            for item_index, claim in enumerate(claims):
                checked_items += 1
                artifact_id = _positive_int(claim.get("artifact_id"))
                capture_id = _positive_int(claim.get("capture_id"))
                url = claim.get("url")
                url_key = _canonical_url(url)
                candidates: list[dict[str, object]] = []
                if artifact_id is not None:
                    candidates = [
                        entry
                        for entry in reference_entries
                        if entry.get("artifact_id") == artifact_id
                    ]
                elif capture_id is not None:
                    candidates = [
                        entry
                        for entry in reference_entries
                        if entry.get("capture_id") == capture_id
                    ]
                elif url_key is not None:
                    candidates = [
                        entry
                        for entry in reference_entries
                        if _canonical_url(entry.get("url")) == url_key
                    ]
                    if not candidates and len(group_url_claims) == 1 and len(group_refs) == 1:
                        candidates = group_refs
                elif kind == "content_type":
                    candidates = group_refs
                if artifact_id is None and candidates:
                    candidate_ids = {
                        int(entry["artifact_id"])
                        for entry in candidates
                        if _positive_int(entry.get("artifact_id")) is not None
                    }
                    if len(candidate_ids) == 1:
                        artifact_id = next(iter(candidate_ids))
                item_issue_codes: list[str] = []
                if kind == "content_type" and _content_type_is_html(
                    claim.get("content_type")
                ):
                    item_issue_codes.append("media_content_type_is_html")
                if artifact_id is None:
                    item_issue_codes.append("media_artifact_ref_missing_or_ambiguous")
                    status = None
                else:
                    status = artifact_status(artifact_id)
                    if status["current_run"] is not True:
                        item_issue_codes.append("media_artifact_not_from_current_run")
                    elif status["exists"] is not True:
                        item_issue_codes.append("media_artifact_missing")
                    elif status["nonempty"] is not True:
                        item_issue_codes.append("media_artifact_empty_or_unreadable")
                    elif status["html_like"] is True:
                        item_issue_codes.append("media_artifact_is_html")
                item_result: dict[str, object] = {
                    "item_index": item_index,
                    "url_fingerprint": _url_fingerprint(url),
                    "artifact_id": artifact_id,
                    "capture_id": capture_id,
                    "issues": item_issue_codes,
                    "passed": not item_issue_codes,
                }
                if status is not None:
                    item_result["artifact"] = dict(status)
                field_result["items"].append(item_result)
                if item_issue_codes:
                    field_result["passed"] = False
                    for code in item_issue_codes:
                        add_issue(
                            code,
                            record_index=record_index,
                            field=field,
                            item_index=item_index,
                            artifact_id=artifact_id,
                            url_fingerprint=_url_fingerprint(url),
                        )
                elif url_key is not None and artifact_id is not None:
                    valid_url_artifacts.append((_url_fingerprint(url) or "", artifact_id))
                    item_results_for_url.append(item_result)
            if field_result["passed"] is not True:
                record_result["passed"] = False
            record_result["fields"].append(field_result)

        artifact_urls: dict[int, set[str]] = {}
        for fingerprint, artifact_id in valid_url_artifacts:
            artifact_urls.setdefault(artifact_id, set()).add(fingerprint)
        duplicates = {
            artifact_id: sorted(fingerprints)
            for artifact_id, fingerprints in artifact_urls.items()
            if len(fingerprints) > 1
        }
        if duplicates:
            record_result["passed"] = False
            record_result["duplicate_artifact_urls"] = [
                {"artifact_id": artifact_id, "url_fingerprints": fingerprints}
                for artifact_id, fingerprints in sorted(duplicates.items())
            ]
            for artifact_id in sorted(duplicates):
                add_issue(
                    "artifact_reused_for_distinct_media_urls",
                    record_index=record_index,
                    artifact_id=artifact_id,
                    url_count=len(duplicates[artifact_id]),
                )
            for item in item_results_for_url:
                if item.get("artifact_id") in duplicates:
                    item["passed"] = False
                    item["issues"].append("artifact_reused_for_distinct_media_urls")
        record_results.append(record_result)

    return {
        "profile": "webarchiver-record-media-integrity-v1",
        "passed": bool(record_results) and issue_count == 0,
        "records": record_results,
        "issues": issue_rows,
        "issue_count": issue_count,
        "issues_omitted": max(0, issue_count - len(issue_rows)),
        "counts": {
            "declared_records": len(records),
            "checked_records": len(record_results),
            "declared_media_fields": len(media_fields),
            "expected_media_count_field_configured": int(
                expected_count_field is not None
            ),
            "checked_fields": checked_fields,
            "checked_items": checked_items,
            "artifact_prefix_reads": len(
                [item for item in artifact_cache.values() if item.get("exists")]
            ),
        },
        "bounds": bounds,
    }


__all__ = ["validate_record_media_integrity"]
