from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import format_datetime
from urllib.parse import quote

from webarchiver.url_identity import replay_url
from webarchiver.scheduler.url_identity import surt_canonical_key
from webarchiver.settings import get_settings
from webarchiver.time import unix_seconds


def memento_headers_for_capture(capture: object, *, original_url: str | None = None) -> dict[str, str]:
    original = original_url or _string_value(capture, "final_url_override")
    instant = _capture_datetime(capture)
    if not original or instant is None:
        return {}
    return {
        "Memento-Datetime": format_datetime(instant, usegmt=True),
        "Link": _memento_link_header(original),
    }


def memento_descriptor_for_capture(
    capture: object,
    *,
    capture_kind: str,
    original_url: str | None = None,
) -> dict[str, object]:
    original = original_url or _string_value(capture, "final_url_override")
    instant = _capture_datetime(capture)
    missing = []
    if not original:
        missing.append("original_url")
    if instant is None:
        missing.append("finished_at")
    if capture_kind != "get":
        return {
            "status": "post_requires_exact_request_identity",
            "missing": missing,
            "memento_available": False,
        }
    descriptor: dict[str, object] = {
        "status": "uri_m_headers_ready" if not missing else "uri_m_headers_not_available",
        "missing": missing,
        "memento_available": not missing,
    }
    if original:
        descriptor.update(
            {
                "original_url": original,
                "timegate_url": timegate_url(original),
                "timemap_url": timemap_urls(original)["json"],
                "timemap_urls": timemap_urls(original),
            }
        )
    if original and instant is not None:
        timestamp = unix_seconds(instant)
        assert timestamp is not None
        descriptor["timestamp"] = timestamp
        descriptor["memento_url"] = replay_url(get_settings().app_origin, timestamp, original)
        descriptor["headers"] = memento_headers_for_capture(capture, original_url=original)
    return descriptor


def timemap_entry(
    *,
    capture_id: int,
    capture_second: int,
    original_url: str,
) -> dict[str, object]:
    return {
        "capture_kind": "get",
        "capture_id": capture_id,
        "timestamp": capture_second,
        "memento_url": replay_url(get_settings().app_origin, capture_second, original_url),
    }


def timemap_link_relations(original_url: str) -> list[str]:
    urls = timemap_urls(original_url)
    return [
        f'<{urls["json"]}>; rel="timemap"; type="application/json"',
        f'<{urls["link"]}>; rel="timemap"; type="application/link-format"',
        f'<{urls["cdxj"]}>; rel="timemap"; type="application/cdxj+plain"',
        f'<{urls["ndjson"]}>; rel="timemap"; type="application/x-ndjson"',
    ]


def timegate_url(original_url: str) -> str:
    return f"/api/replay/timegate?url={quote(_link_uri(original_url), safe='')}"


def timemap_urls(original_url: str) -> dict[str, str]:
    encoded = quote(_link_uri(original_url), safe="")
    base = f"/api/replay/timemap?url={encoded}"
    return {
        "json": base,
        "link": f"{base}&format=link",
        "cdxj": f"{base}&format=cdxj",
        "ndjson": f"{base}&format=ndjson",
    }


def cdxj_lookup_key_evidence(url: str, *, capture_second: int) -> dict[str, object]:
    urlkey = cdxj_urlkey(url)
    timestamp = cdxj_timestamp(capture_second)
    return {
        "profile": "cdxj-format-key-v1",
        "source": "replay.memento.cdxj_lookup_key_evidence",
        "lookup_scope": "format_adapter_only",
        "urlkey": urlkey,
        "timestamp": timestamp,
        "lookup_key": f"{urlkey} {timestamp}",
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "runtime_lookup_source": "get_captures",
        "limitations": ["diagnostic_format_only", "not_runtime_identity", "not_archive_record_locator"],
    }


def cdxj_urlkey(url: str) -> str:
    return surt_canonical_key(url)


def cdxj_timestamp(value: int | datetime) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        instant = datetime.fromtimestamp(value, tz=UTC)
    elif isinstance(value, datetime):
        instant = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    else:
        raise TypeError("CDXJ timestamp requires Unix seconds or datetime")
    return instant.strftime("%Y%m%d%H%M%S")


def http_datetime(timestamp: int) -> str:
    return format_datetime(datetime.fromtimestamp(timestamp, tz=UTC), usegmt=True)


def _capture_datetime(capture: object) -> datetime | None:
    value = _value(capture, "finished_at")
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _value(capture: object, field: str) -> object:
    return capture.get(field) if isinstance(capture, Mapping) else getattr(capture, field, None)


def _string_value(capture: object, field: str) -> str | None:
    value = _value(capture, field)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _link_uri(value: str) -> str:
    return value.strip().replace("\r", "").replace("\n", "").replace("<", "%3C").replace(">", "%3E")


def _memento_link_header(original_url: str) -> str:
    safe_original = _link_uri(original_url)
    links = [
        f'<{safe_original}>; rel="original"',
        f'<{timegate_url(safe_original)}>; rel="timegate"',
        *timemap_link_relations(safe_original),
    ]
    return ", ".join(links)


__all__ = [
    "cdxj_lookup_key_evidence",
    "cdxj_timestamp",
    "cdxj_urlkey",
    "http_datetime",
    "memento_descriptor_for_capture",
    "memento_headers_for_capture",
    "timegate_url",
    "timemap_entry",
    "timemap_link_relations",
    "timemap_urls",
]
