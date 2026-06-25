from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from sqlalchemy.orm import Session

from webarchiver.replay import memento_formats, memento_service

TIMEMAP_MEDIA_TYPES = {
    "link": "application/link-format",
    "cdxj": "application/cdxj+plain",
    "ndjson": "application/x-ndjson",
}


@dataclass(frozen=True, slots=True)
class TimemapHttpResult:
    payload: dict[str, object] | None = None
    content: str | None = None
    media_type: str | None = None

    @property
    def is_payload(self) -> bool:
        return self.payload is not None


@dataclass(frozen=True, slots=True)
class TimegateRedirect:
    memento_url: str
    link_header: str


def parse_timegate_datetime(value: str | None) -> datetime | None:
    if value is None or not value.strip():
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid memento datetime") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def timemap_page_limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < 1 or limit > 5000:
        raise ValueError("limit must be between 1 and 5000")
    return limit


def decode_timemap_cursor(cursor: str | None) -> tuple[str, str, int] | None:
    if cursor is None or not cursor.strip():
        return None
    timestamp, separator, rest = cursor.strip().partition(":")
    if not separator:
        raise ValueError("invalid timemap cursor")
    capture_kind, separator, capture_id_text = rest.partition(":")
    if not separator:
        raise ValueError("invalid timemap cursor")
    if len(timestamp) != 14 or not timestamp.isdigit() or capture_kind not in {"get", "post"}:
        raise ValueError("invalid timemap cursor")
    try:
        capture_id = int(capture_id_text)
    except ValueError as exc:
        raise ValueError("invalid timemap cursor") from exc
    if capture_id < 1:
        raise ValueError("invalid timemap cursor")
    return timestamp, capture_kind, capture_id


def timemap_http_result(
    db: Session,
    *,
    url: str,
    timemap_format: str | None,
    limit: int,
    cursor: str | None,
    accept: str | None,
) -> TimemapHttpResult:
    selected_format = memento_formats.resolve_timemap_format(timemap_format, accept)
    if selected_format not in {"json", "link", "cdxj", "ndjson"}:
        raise ValueError("unsupported timemap format")
    page_limit = timemap_page_limit(limit)
    after = decode_timemap_cursor(cursor)
    page = memento_service.timemap_page_records(db, url, page_limit=page_limit, after=after)
    mementos = page["mementos"]
    cdxj_mementos = page["cdxj_mementos"]
    has_more = bool(page["has_more"])
    if selected_format == "link":
        return TimemapHttpResult(
            content=memento_formats.timemap_link_format(url, mementos),
            media_type=TIMEMAP_MEDIA_TYPES["link"],
        )
    if selected_format == "cdxj":
        return TimemapHttpResult(
            content=memento_formats.timemap_cdxj_format(url, cdxj_mementos),
            media_type=TIMEMAP_MEDIA_TYPES["cdxj"],
        )
    if selected_format == "ndjson":
        return TimemapHttpResult(
            content=memento_formats.timemap_ndjson_format(url, mementos),
            media_type=TIMEMAP_MEDIA_TYPES["ndjson"],
        )
    return TimemapHttpResult(
        payload={
            "original_url": url,
            "timemap_format": "application/json",
            "timegate_url": memento_formats.timegate_url(url),
            "timemap_urls": memento_formats.timemap_urls(url),
            "count": len(mementos),
            "page": {
                "limit": page_limit,
                "returned_count": len(mementos),
                "has_more": has_more,
                "next_cursor": memento_formats.timemap_next_cursor(mementos) if has_more else None,
                "index_source": str(page["index_source"]),
                "cursor": cursor,
                "raw_url_persisted": False,
                "payload_bytes_returned": False,
                "limitations": [
                    "bounded_timemap_page",
                    "cursor_uses_urlkey_timestamp_capture_id",
                    "not_full_timemap_when_has_more",
                    "not_global_cdx_server",
                    "not_access_control_decision",
                    "raw_url_not_returned",
                    "payload_bytes_not_returned",
                ],
            },
            "mementos": mementos,
        }
    )


def timegate_redirect(
    db: Session,
    *,
    url: str,
    datetime_value: str | None,
    accept_datetime: str | None,
) -> TimegateRedirect | None:
    selected = memento_service.timegate_memento(
        db,
        url,
        requested_datetime=parse_timegate_datetime(datetime_value or accept_datetime),
    )
    if selected is None:
        return None
    memento_url = selected.get("memento_url")
    memento_datetime = selected.get("datetime")
    if not isinstance(memento_url, str) or not isinstance(memento_datetime, str):
        return None
    return TimegateRedirect(
        memento_url=memento_url,
        link_header=memento_formats.timegate_link_header(
            url,
            memento_url=memento_url,
            memento_datetime=memento_datetime,
        ),
    )


__all__ = [
    "TimegateRedirect",
    "TimemapHttpResult",
    "decode_timemap_cursor",
    "parse_timegate_datetime",
    "timegate_redirect",
    "timemap_http_result",
    "timemap_page_limit",
]
