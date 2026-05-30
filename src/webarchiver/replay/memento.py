from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import quote

from webarchiver.scheduler.url_identity import surt_canonical_key


def memento_headers_for_capture(capture: object) -> dict[str, str]:
    original_url = _value(capture, "final_url")
    memento_datetime = _memento_datetime(capture)
    if not isinstance(original_url, str) or not original_url.strip() or memento_datetime is None:
        return {}
    original = original_url.strip()
    return {
        "Memento-Datetime": memento_datetime,
        "Link": _memento_link_header(original),
    }


def memento_descriptor_for_capture(capture: object, *, capture_kind: str, capture_id: int) -> dict[str, object]:
    headers = memento_headers_for_capture(capture)
    original_url = _value(capture, "final_url")
    missing = []
    if not isinstance(original_url, str) or not original_url.strip():
        missing.append("final_url")
    if _memento_datetime(capture) is None:
        missing.append("capture_datetime")
    descriptor: dict[str, object] = {
        "status": "uri_m_headers_ready" if not missing else "uri_m_headers_not_available",
        "memento_url": f"/api/replay/{capture_kind}/{capture_id}/render",
        "missing": missing,
    }
    if isinstance(original_url, str) and original_url.strip():
        original = original_url.strip()
        descriptor["timegate_url"] = f"/api/replay/timegate?url={quote(original, safe='')}"
        descriptor["timemap_url"] = f"/api/replay/timemap?url={quote(original, safe='')}"
        descriptor["timemap_urls"] = _timemap_urls(original)
        descriptor["original_url"] = original
    if headers:
        descriptor["headers"] = headers
    return descriptor


def memento_timemap_entry_for_capture(capture: object, *, capture_kind: str) -> dict[str, object] | None:
    capture_id = _value(capture, "id")
    if not isinstance(capture_id, int):
        return None
    descriptor = memento_descriptor_for_capture(capture, capture_kind=capture_kind, capture_id=capture_id)
    headers = descriptor.get("headers")
    if not isinstance(headers, dict) or not isinstance(headers.get("Memento-Datetime"), str):
        return None
    return {
        "capture_kind": capture_kind,
        "capture_id": capture_id,
        "datetime": headers["Memento-Datetime"],
        "memento_url": descriptor["memento_url"],
    }


def timemap_link_relations(original_url: str) -> list[str]:
    safe_original = _link_uri(original_url)
    encoded_original = quote(safe_original, safe="")
    timemap_url = f"/api/replay/timemap?url={encoded_original}"
    return [
        f'<{timemap_url}>; rel="timemap"; type="application/json"',
        f'<{timemap_url}&format=link>; rel="timemap"; type="application/link-format"',
        f'<{timemap_url}&format=cdxj>; rel="timemap"; type="application/cdxj+plain"',
        f'<{timemap_url}&format=ndjson>; rel="timemap"; type="application/x-ndjson"',
    ]


def cdxj_lookup_key_evidence(url: str, *, capture_datetime: datetime) -> dict[str, object]:
    urlkey = cdxj_urlkey(url)
    timestamp = cdxj_timestamp(capture_datetime)
    return {
        "profile": "pywb-cdxj-inspired-replay-lookup-key-v1",
        "source": "replay.memento.cdxj_lookup_key_evidence",
        "lookup_scope": "urlkey_timestamp",
        "urlkey": urlkey,
        "timestamp": timestamp,
        "lookup_key": f"{urlkey} {timestamp}",
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "raw_url_persisted": False,
        "limitations": [
            "diagnostic_lookup_key_only",
            "not_runtime_lookup",
            "not_global_cdx_server",
            "not_archive_record_locator",
            "not_access_control_decision",
        ],
    }


def replay_urlkey_index_plan(
    *,
    expected_url_count: int = 1_000_000_000,
    expected_capture_count: int = 100_000_000_000,
    average_index_record_bytes: int = 192,
    average_latest_pointer_bytes: int = 80,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_url_count, bool) or expected_url_count < 1:
        raise ValueError("expected_url_count must be >= 1")
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(average_index_record_bytes, bool) or average_index_record_bytes < 1:
        raise ValueError("average_index_record_bytes must be >= 1")
    if isinstance(average_latest_pointer_bytes, bool) or average_latest_pointer_bytes < 1:
        raise ValueError("average_latest_pointer_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    capture_index_bytes = expected_capture_count * average_index_record_bytes
    latest_pointer_bytes = expected_url_count * average_latest_pointer_bytes
    per_shard_capture_count = math.ceil(expected_capture_count / shard_count)
    per_shard_url_count = math.ceil(expected_url_count / shard_count)
    per_shard_capture_bytes = per_shard_capture_count * average_index_record_bytes
    per_shard_latest_bytes = per_shard_url_count * average_latest_pointer_bytes

    return {
        "profile": "pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1",
        "source": "replay.memento.replay_urlkey_index_plan",
        "index_model": "persistent_urlkey_timestamp_capture_lookup",
        "expected_url_count": expected_url_count,
        "expected_capture_count": expected_capture_count,
        "mean_captures_per_url": round(expected_capture_count / expected_url_count, 3),
        "key_shape": {
            "partition_key": "urlkey_hash_prefix",
            "sort_key_fields": ["urlkey", "timestamp", "capture_kind", "capture_id"],
            "lookup_patterns": ["exact_urlkey_nearest_timestamp", "urlkey_prefix_range"],
            "timestamp_order": "ascending_cdxj_timestamp",
            "canonicalization": "scheduler.url_identity.surt_canonical_key",
        },
        "index_record_fields": [
            "urlkey",
            "timestamp",
            "capture_kind",
            "capture_id",
            "status",
            "mime",
            "digest",
            "archive_filename",
            "archive_offset",
            "archive_length",
        ],
        "capture_index": {
            "average_record_bytes": average_index_record_bytes,
            "estimated_bytes": capture_index_bytes,
            "estimated_tebibytes": round(capture_index_bytes / (1024**4), 3),
            "shard_count": shard_count,
            "per_shard_capture_count": per_shard_capture_count,
            "per_shard_estimated_bytes": per_shard_capture_bytes,
            "per_shard_estimated_gibibytes": round(per_shard_capture_bytes / (1024**3), 3),
        },
        "latest_pointer_index": {
            "average_record_bytes": average_latest_pointer_bytes,
            "estimated_bytes": latest_pointer_bytes,
            "estimated_gibibytes": round(latest_pointer_bytes / (1024**3), 3),
            "per_shard_url_count": per_shard_url_count,
            "per_shard_estimated_bytes": per_shard_latest_bytes,
            "per_shard_estimated_mibibytes": round(per_shard_latest_bytes / (1024**2), 3),
        },
        "raw_url_persisted": False,
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "minimal_persisted_index_exists",
            "not_latest_pointer_index",
            "not_global_cdx_server",
            "not_archive_record_locator_source_of_truth",
            "not_access_control_decision",
            "surt_lookup_key_runtime",
        ],
    }


def cdxj_urlkey(url: str) -> str:
    return surt_canonical_key(url)


def cdxj_timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")


def _timemap_urls(original_url: str) -> dict[str, str]:
    safe_original = _link_uri(original_url)
    encoded_original = quote(safe_original, safe="")
    base = f"/api/replay/timemap?url={encoded_original}"
    return {
        "json": base,
        "link": f"{base}&format=link",
        "cdxj": f"{base}&format=cdxj",
        "ndjson": f"{base}&format=ndjson",
    }


def _value(capture: object, field: str) -> object:
    if isinstance(capture, Mapping):
        return capture.get(field)
    return getattr(capture, field, None)


def _memento_datetime(capture: object) -> str | None:
    value = _value(capture, "finished_at") or _value(capture, "started_at")
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return format_datetime(value.astimezone(timezone.utc), usegmt=True)


def _link_uri(value: str) -> str:
    return value.strip().replace("\r", "").replace("\n", "").replace("<", "%3C").replace(">", "%3E")


def _memento_link_header(original_url: str) -> str:
    safe_original = _link_uri(original_url)
    encoded_original = quote(safe_original, safe="")
    links = [
        f'<{safe_original}>; rel="original"',
        f'</api/replay/timegate?url={encoded_original}>; rel="timegate"',
        *timemap_link_relations(safe_original),
    ]
    return ", ".join(links)
