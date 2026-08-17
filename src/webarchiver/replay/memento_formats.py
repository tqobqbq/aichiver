from __future__ import annotations

import json

from webarchiver.capture_identity import parse_capture_id_wire
from webarchiver.replay.memento import (
    _link_uri,
    cdxj_timestamp,
    cdxj_urlkey,
    http_datetime,
    timegate_url,
    timemap_link_relations,
    timemap_urls,
)


def resolve_timemap_format(query_format: str | None, accept: str | None) -> str:
    if query_format is not None:
        return query_format.strip().lower() or "json"
    selected: tuple[float, int, str] | None = None
    if accept:
        for index, media_range in enumerate(accept.split(",")):
            candidate_format = timemap_format_for_media_range(media_range)
            quality = media_range_quality(media_range)
            if candidate_format is None or quality <= 0:
                continue
            candidate = (quality, -index, candidate_format)
            if selected is None or candidate > selected:
                selected = candidate
    return selected[2] if selected is not None else "json"


def timemap_format_for_media_range(media_range: str) -> str | None:
    return {
        "application/link-format": "link",
        "application/cdxj+plain": "cdxj",
        "application/x-ndjson": "ndjson",
        "application/json": "json",
        "application/*": "json",
        "*/*": "json",
    }.get(media_range.split(";", 1)[0].strip().lower())


def media_range_quality(media_range: str) -> float:
    for parameter in media_range.split(";")[1:]:
        key, separator, value = parameter.strip().partition("=")
        if separator and key.lower() == "q":
            try:
                return float(value)
            except ValueError:
                return 0.0
    return 1.0


def timegate_link_header(original_url: str, *, memento_url: str, timestamp: int) -> str:
    return ", ".join(
        [
            f'<{_link_uri(original_url)}>; rel="original"',
            *timemap_link_relations(original_url),
            f'<{memento_url}>; rel="memento"; datetime="{http_datetime(timestamp)}"',
        ]
    )


def timemap_link_format(original_url: str, mementos: list[dict[str, object]]) -> str:
    urls = timemap_urls(original_url)
    lines = [
        f'<{_link_uri(original_url)}>; rel="original"',
        f'<{timegate_url(original_url)}>; rel="timegate"',
        f'<{urls["link"]}>; rel="self"; type="application/link-format"',
    ]
    for entry in mementos:
        url = entry.get("memento_url")
        timestamp = entry.get("timestamp")
        if isinstance(url, str) and isinstance(timestamp, int):
            lines.append(f'<{url}>; rel="memento"; datetime="{http_datetime(timestamp)}"')
    return "\n".join(lines)


def timemap_next_cursor(mementos: list[dict[str, object]]) -> str | None:
    value = timemap_cursor_value(mementos[-1]) if mementos else None
    return f"{value[0]}:{value[1]}" if value is not None else None


def timemap_cursor_value(entry: dict[str, object]) -> tuple[int, int] | None:
    timestamp = entry.get("timestamp")
    capture_id = entry.get("capture_id")
    if not isinstance(timestamp, int) or isinstance(timestamp, bool):
        return None
    try:
        parsed_capture_id = parse_capture_id_wire(capture_id)
    except (TypeError, ValueError, OverflowError):
        return None
    return timestamp, parsed_capture_id


def timemap_cdxj_format(original_url: str, mementos: list[tuple[dict[str, object], object]]) -> str:
    safe_original = link_uri(original_url)
    urlkey = cdxj_urlkey(safe_original)
    lines: list[str] = []
    for entry, capture in mementos:
        timestamp = entry.get("timestamp")
        if not isinstance(timestamp, int):
            continue
        metadata = {
            "url": safe_original,
            "mime": capture_mime(capture),
            "status": capture_status(capture),
            "memento_url": entry.get("memento_url"),
            "capture_kind": "get",
            "capture_id": entry.get("capture_id"),
        }
        lines.append(
            f"{urlkey} {cdxj_timestamp(timestamp)} "
            + json.dumps(metadata, separators=(",", ":"), ensure_ascii=True)
        )
    return "\n".join(lines)


def timemap_ndjson_format(original_url: str, mementos: list[dict[str, object]]) -> str:
    safe_original = link_uri(original_url)
    return "\n".join(
        json.dumps({"original_url": safe_original, **entry}, separators=(",", ":"), ensure_ascii=True)
        for entry in mementos
    )


def capture_mime(capture: object) -> str:
    value = getattr(capture, "replay_mime", None) or getattr(capture, "mime", None)
    return value.split(";", 1)[0].strip().lower() if isinstance(value, str) and value.strip() else "application/octet-stream"


def capture_status(capture: object) -> str:
    value = getattr(capture, "http_status", None)
    return str(value) if isinstance(value, int) else "0"


__all__ = [
    "capture_mime",
    "capture_status",
    "media_range_quality",
    "resolve_timemap_format",
    "timegate_link_header",
    "timemap_cdxj_format",
    "timemap_cursor_value",
    "timemap_format_for_media_range",
    "timemap_link_format",
    "timemap_ndjson_format",
    "timemap_next_cursor",
]
