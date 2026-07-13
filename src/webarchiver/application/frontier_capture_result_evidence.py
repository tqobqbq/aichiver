from __future__ import annotations

import hashlib
import json

_SAVED_RECORD_IDENTITY_EVIDENCE_PROFILE = "airbyte-singer-inspired-saved-record-identity-v1"
_SAVED_RECORD_IDENTITY_DIGEST_LIMIT = 5


def capture_result_evidence(result: dict | None) -> dict[str, object]:
    if not isinstance(result, dict):
        return {}
    evidence: dict[str, object] = {}
    page_topic_score = result.get("page_topic_score")
    if isinstance(page_topic_score, int) and not isinstance(page_topic_score, bool):
        evidence["page_topic_score"] = page_topic_score
    content_type = result.get("content_type")
    if isinstance(content_type, str) and content_type:
        evidence["content_type"] = content_type
    page_quality = result.get("page_quality")
    if isinstance(page_quality, dict):
        evidence["page_quality"] = page_quality
    relevant_child_count = result.get("relevant_child_count")
    if isinstance(relevant_child_count, int) and not isinstance(relevant_child_count, bool):
        evidence["relevant_child_count"] = relevant_child_count
    discovered_count = discovered_count_from_result(result)
    summary: dict[str, object] = {}
    status = result.get("status")
    if isinstance(status, str) and status:
        summary["capture_result_status"] = status
    if discovered_count is not None:
        evidence["discovered_count"] = discovered_count
        summary["discovered_count"] = discovered_count
    discovered_preview = result.get("discovered_preview")
    if isinstance(discovered_preview, list):
        summary["discovered_preview_count"] = len(discovered_preview)
    structured_fields = result.get("structured_fields")
    if isinstance(structured_fields, dict):
        summary["structured_field_count"] = len(structured_fields)
    saved_record_count = result.get("saved_record_count")
    if isinstance(saved_record_count, int):
        summary["saved_record_count"] = saved_record_count
    saved_tables = result.get("saved_tables")
    if isinstance(saved_tables, list):
        summary["saved_tables"] = [str(table) for table in saved_tables if table]
    record_identity_evidence = saved_record_identity_evidence(result)
    if record_identity_evidence is not None:
        summary["record_identity_evidence"] = record_identity_evidence
    if summary:
        evidence["saved_information_summary"] = summary
    fanout_summary = discovery_fanout_summary(
        discovered_count=discovered_count,
        result=result,
    )
    if fanout_summary is not None:
        evidence["discovery_fanout_summary"] = fanout_summary
    return evidence


def discovered_count_from_result(result: dict[str, object]) -> int | None:
    discovered_count = result.get("discovered_count")
    if isinstance(discovered_count, int):
        return discovered_count
    for key in ("discovered_preview", "discovered_urls", "route_discovered_urls"):
        value = result.get(key)
        if isinstance(value, list):
            return len(value)
    return None


def discovery_fanout_summary(
    *,
    discovered_count: int | None,
    result: dict[str, object],
) -> dict[str, object] | None:
    if discovered_count is None:
        return None
    preview = result.get("discovered_preview")
    preview_count = len(preview) if isinstance(preview, list) else 0
    return {
        "profile": "irlbot-inspired-discovery-fanout-v1",
        "source": "capture_result_discovery_evidence",
        "discovered_count": discovered_count,
        "preview_count": preview_count,
        "preview_truncated": preview_count < discovered_count,
        "fanout_bucket": discovery_fanout_bucket(discovered_count),
        "raw_url_list_persisted": False,
        "limitations": [
            "count_only",
            "not_spam_classifier",
            "not_execution_control_state",
        ],
    }


def discovery_fanout_bucket(discovered_count: int) -> str:
    if discovered_count >= 1000:
        return "very_high"
    if discovered_count >= 100:
        return "high"
    if discovered_count >= 10:
        return "medium"
    if discovered_count > 0:
        return "low"
    return "none"


def saved_record_identity_evidence(result: dict[str, object]) -> dict[str, object] | None:
    records, source = saved_record_identity_records(result)
    if not records:
        return None
    record_identity = result.get("record_identity")
    identity_payload = record_identity if isinstance(record_identity, dict) else {}
    key_fields = _string_list(identity_payload.get("key_fields"))
    incremental_cursor_field = _non_empty_string(identity_payload.get("incremental_cursor_field"))
    record_type = _non_empty_string(identity_payload.get("record_type")) or _non_empty_string(result.get("record_type"))
    identity_digests = sorted(
        {
            _canonical_json_digest(
                saved_record_identity_payload(
                    record,
                    key_fields=key_fields,
                    record_type=record_type,
                )
            )
            for record in records
        }
    )
    if not identity_digests:
        return None
    evidence: dict[str, object] = {
        "profile": _SAVED_RECORD_IDENTITY_EVIDENCE_PROFILE,
        "source": source,
        "record_count": len(records),
        "key_fields": key_fields,
        "field_names": sorted({str(key) for record in records for key in record if str(key)}),
        "identity_digest_count": len(identity_digests),
        "identity_digest_preview_limit": _SAVED_RECORD_IDENTITY_DIGEST_LIMIT,
        "identity_digests": identity_digests[:_SAVED_RECORD_IDENTITY_DIGEST_LIMIT],
        "identity_digests_truncated": len(identity_digests) > _SAVED_RECORD_IDENTITY_DIGEST_LIMIT,
        "limitations": [
            "compact_identity_evidence_only",
            "raw_record_not_persisted",
            "not_entity_store",
            "not_deduplication_decision",
        ],
    }
    if record_type is not None:
        evidence["record_type"] = record_type
    if incremental_cursor_field is not None:
        evidence["incremental_cursor_field"] = incremental_cursor_field
        cursor_digests = sorted(
            {
                _canonical_json_digest(record[incremental_cursor_field])
                for record in records
                if incremental_cursor_field in record
            }
        )
        if len(cursor_digests) == 1:
            evidence["cursor_value_digest"] = cursor_digests[0]
        elif len(cursor_digests) > 1:
            evidence["cursor_value_digest_count"] = len(cursor_digests)
            evidence["cursor_value_digests"] = cursor_digests[:_SAVED_RECORD_IDENTITY_DIGEST_LIMIT]
            evidence["cursor_value_digests_truncated"] = len(cursor_digests) > _SAVED_RECORD_IDENTITY_DIGEST_LIMIT
    return evidence


def saved_record_identity_records(
    result: dict[str, object],
) -> tuple[list[dict[str, object]], str]:
    saved_records = result.get("saved_records")
    if isinstance(saved_records, list):
        records = [record for record in saved_records if isinstance(record, dict)]
        if records:
            return records, "script_result.saved_records"
    records = result.get("records")
    if isinstance(records, list):
        normalized = [record for record in records if isinstance(record, dict)]
        if normalized:
            return normalized, "script_result.records"
    structured_fields = result.get("structured_fields")
    if isinstance(structured_fields, dict) and structured_fields:
        return [structured_fields], "script_result.structured_fields"
    fields = result.get("fields")
    if isinstance(fields, dict) and fields:
        return [fields], "script_result.fields"
    return [], "script_result"


def saved_record_identity_payload(
    record: dict[str, object],
    *,
    key_fields: list[str],
    record_type: str | None,
) -> dict[str, object]:
    present_key_values = {field: record[field] for field in key_fields if field in record}
    if key_fields and len(present_key_values) == len(key_fields):
        payload: dict[str, object] = {"key_fields": present_key_values}
    else:
        payload = {"record": record}
    if record_type is not None:
        payload["record_type"] = record_type
    return payload


def _canonical_json_digest(value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _non_empty_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    for item in value:
        text = _non_empty_string(item)
        if text is not None and text not in items:
            items.append(text)
    return items
