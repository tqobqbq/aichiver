from __future__ import annotations

import json
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from webarchiver.replay.memento import cdxj_timestamp as memento_cdxj_timestamp
from webarchiver.replay.memento import cdxj_urlkey, timemap_link_relations


def resolve_timemap_format(query_format: str | None, accept: str | None) -> str:
    if query_format is not None:
        normalized = query_format.strip().lower()
        return normalized or "json"
    selected: tuple[float, int, str] | None = None
    if accept:
        for index, media_range in enumerate(accept.split(",")):
            timemap_format = timemap_format_for_media_range(media_range)
            if timemap_format is None:
                continue
            quality = media_range_quality(media_range)
            if quality <= 0:
                continue
            candidate = (quality, -index, timemap_format)
            if selected is None or candidate > selected:
                selected = candidate
    return selected[2] if selected is not None else "json"


def timemap_format_for_media_range(media_range: str) -> str | None:
    media_type = media_range.split(";", 1)[0].strip().lower()
    if media_type == "application/link-format":
        return "link"
    if media_type == "application/cdxj+plain":
        return "cdxj"
    if media_type == "application/x-ndjson":
        return "ndjson"
    if media_type in {"application/json", "application/*", "*/*"}:
        return "json"
    return None


def media_range_quality(media_range: str) -> float:
    for parameter in media_range.split(";")[1:]:
        key, separator, value = parameter.strip().partition("=")
        if separator and key.lower() == "q":
            try:
                return float(value)
            except ValueError:
                return 0.0
    return 1.0


def timegate_link_header(original_url: str, *, memento_url: str, memento_datetime: str) -> str:
    safe_original = link_uri(original_url)
    links = [
        f'<{safe_original}>; rel="original"',
        *timemap_link_relations(safe_original),
        f'<{memento_url}>; rel="memento"; datetime="{memento_datetime}"',
    ]
    return ", ".join(links)


def timemap_link_format(original_url: str, mementos: list[dict[str, object]]) -> str:
    safe_original = link_uri(original_url)
    encoded_original = quote(safe_original, safe="")
    lines = [
        f'<{safe_original}>; rel="original"',
        f'</api/replay/timegate?url={encoded_original}>; rel="timegate"',
        f'</api/replay/timemap?url={encoded_original}&format=link>; rel="self"; type="application/link-format"',
    ]
    for entry in mementos:
        memento_url = entry.get("memento_url")
        memento_datetime = entry.get("datetime")
        if isinstance(memento_url, str) and isinstance(memento_datetime, str):
            lines.append(f'<{memento_url}>; rel="memento"; datetime="{memento_datetime}"')
    return "\n".join(lines)


def timegate_url(original_url: str) -> str:
    return f"/api/replay/timegate?url={quote(link_uri(original_url), safe='')}"


def timemap_urls(original_url: str) -> dict[str, str]:
    encoded_original = quote(link_uri(original_url), safe="")
    base = f"/api/replay/timemap?url={encoded_original}"
    return {
        "json": base,
        "link": f"{base}&format=link",
        "cdxj": f"{base}&format=cdxj",
        "ndjson": f"{base}&format=ndjson",
    }


def timemap_cursor_after(entry: dict[str, object], *, after: tuple[str, str, int] | None) -> bool:
    if after is None:
        return True
    value = timemap_cursor_value(entry)
    return value is not None and value > after


def timemap_entry_sort_key(entry: dict[str, object]) -> tuple[str, str, int]:
    value = timemap_cursor_value(entry)
    if value is not None:
        return value
    timestamp = cdxj_timestamp(entry) or ""
    capture_kind = entry.get("capture_kind")
    capture_id = entry.get("capture_id")
    return (
        timestamp,
        capture_kind if isinstance(capture_kind, str) else "",
        capture_id if isinstance(capture_id, int) else -1,
    )


def timemap_next_cursor(mementos: list[dict[str, object]]) -> str | None:
    if not mementos:
        return None
    value = timemap_cursor_value(mementos[-1])
    if value is None:
        return None
    timestamp, capture_kind, capture_id = value
    return f"{timestamp}:{capture_kind}:{capture_id}"


def timemap_cursor_value(entry: dict[str, object]) -> tuple[str, str, int] | None:
    timestamp = cdxj_timestamp(entry)
    capture_kind = entry.get("capture_kind")
    capture_id = entry.get("capture_id")
    if timestamp is None or not isinstance(capture_kind, str) or not isinstance(capture_id, int):
        return None
    return timestamp, capture_kind, capture_id


def timemap_cursor_datetime(timestamp: str) -> datetime:
    return datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def timemap_cdxj_format(original_url: str, mementos: list[tuple[dict[str, object], object]]) -> str:
    safe_original = link_uri(original_url)
    urlkey = cdxj_urlkey(safe_original)
    lines = []
    for entry, capture in mementos:
        timestamp = cdxj_timestamp(entry)
        if timestamp is None:
            continue
        metadata = {
            "url": safe_original,
            "mime": capture_mime(capture),
            "status": capture_status(capture),
            "memento_url": entry.get("memento_url"),
            "capture_kind": entry.get("capture_kind"),
            "capture_id": entry.get("capture_id"),
        }
        lines.append(f"{urlkey} {timestamp} {json.dumps(metadata, separators=(',', ':'), ensure_ascii=True)}")
    return "\n".join(lines)


def timemap_ndjson_format(original_url: str, mementos: list[dict[str, object]]) -> str:
    safe_original = link_uri(original_url)
    return "\n".join(
        json.dumps({"original_url": safe_original, **entry}, separators=(",", ":"), ensure_ascii=True)
        for entry in mementos
    )


def cdxj_timestamp(entry: dict[str, object]) -> str | None:
    parsed = parse_memento_datetime(entry)
    return memento_cdxj_timestamp(parsed) if parsed is not None else None


def parse_memento_datetime(entry: dict[str, object]) -> datetime | None:
    value = entry.get("datetime")
    if not isinstance(value, str):
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def capture_mime(capture: object) -> str:
    direct_mime = getattr(capture, "mime", None)
    if isinstance(direct_mime, str) and direct_mime.strip():
        return direct_mime.split(";", 1)[0].strip().lower() or "application/octet-stream"
    return "application/octet-stream"


def capture_status(capture: object) -> str:
    try:
        return str(int(getattr(capture, "http_status", 0) or 0))
    except (TypeError, ValueError):
        return "0"


def link_uri(value: str) -> str:
    return value.strip().replace("\r", "").replace("\n", "").replace("<", "%3C").replace(">", "%3E")


def memento_entry_sort_key(entry: dict[str, object]) -> tuple[object, int, int]:
    parsed = parse_memento_datetime(entry)
    capture_id = entry.get("capture_id")
    return (
        parsed or "",
        capture_id if isinstance(capture_id, int) else -1,
        0 if entry.get("capture_kind") == "get" else 1,
    )


__all__ = [
    "capture_mime",
    "capture_status",
    "cdxj_timestamp",
    "link_uri",
    "media_range_quality",
    "memento_entry_sort_key",
    "parse_memento_datetime",
    "resolve_timemap_format",
    "timegate_link_header",
    "timegate_url",
    "timemap_cdxj_format",
    "timemap_cursor_after",
    "timemap_cursor_datetime",
    "timemap_cursor_value",
    "timemap_entry_sort_key",
    "timemap_format_for_media_range",
    "timemap_link_format",
    "timemap_ndjson_format",
    "timemap_next_cursor",
    "timemap_urls",
]
