from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime

from sqlalchemy.orm import Session

from aichiver.capture_identity import parse_capture_id_wire
import aichiver.replay.memento_formats as memento_formats
import aichiver.replay.memento_service as memento_service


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


def parse_accept_datetime(value: str | None) -> int | None:
    if value is None or not value.strip():
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid Accept-Datetime header") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def timemap_page_limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < 1 or limit > 5000:
        raise ValueError("limit must be between 1 and 5000")
    return limit


def decode_timemap_cursor(cursor: str | None) -> tuple[int, int] | None:
    if cursor is None or not cursor.strip():
        return None
    timestamp_text, separator, capture_id_text = cursor.strip().partition(":")
    if (
        not separator
        or not timestamp_text
        or not timestamp_text.isascii()
        or not timestamp_text.isdecimal()
        or (len(timestamp_text) > 1 and timestamp_text.startswith("0"))
    ):
        raise ValueError("invalid timemap cursor")
    try:
        capture_id = parse_capture_id_wire(capture_id_text)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid timemap cursor") from exc
    timestamp = int(timestamp_text)
    if timestamp < 0:
        raise ValueError("invalid timemap cursor")
    return timestamp, capture_id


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
    page = memento_service.timemap_page_records(
        db,
        url,
        page_limit=page_limit,
        after=decode_timemap_cursor(cursor),
    )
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
            "count": len(mementos),
            "page": {
                "limit": page_limit,
                "returned_count": len(mementos),
                "has_more": has_more,
                "next_cursor": memento_formats.timemap_next_cursor(mementos) if has_more else None,
                "source": "get_captures",
                "cursor": cursor,
            },
            "mementos": mementos,
        }
    )


def timegate_redirect(
    db: Session,
    *,
    url: str,
    timestamp: int | None,
    accept_datetime: str | None,
) -> TimegateRedirect | None:
    target = timestamp if timestamp is not None else parse_accept_datetime(accept_datetime)
    selected = memento_service.timegate_memento(db, url, target_second=target)
    if selected is None:
        return None
    memento_url = selected.get("memento_url")
    selected_timestamp = selected.get("timestamp")
    if not isinstance(memento_url, str) or not isinstance(selected_timestamp, int):
        return None
    return TimegateRedirect(
        memento_url=memento_url,
        link_header=memento_formats.timegate_link_header(
            url,
            memento_url=memento_url,
            timestamp=selected_timestamp,
        ),
    )


__all__ = [
    "TimegateRedirect",
    "TimemapHttpResult",
    "decode_timemap_cursor",
    "parse_accept_datetime",
    "timegate_redirect",
    "timemap_http_result",
    "timemap_page_limit",
]
