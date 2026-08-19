from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy.orm import Session

from aichiver.capture_identity import CAPTURE_GENERATOR_SLOT, unpack_capture_id
import aichiver.replay.capture_lookup as capture_lookup
from aichiver.replay.memento import timemap_entry
from aichiver.url_identity import canonical_wire_url


def timemap_page_records(
    db: Session,
    url: str,
    *,
    page_limit: int,
    after: tuple[int, int] | None,
) -> dict[str, object]:
    original = canonical_wire_url(url)
    after_capture_id = _timemap_after_capture_id(after)
    selections = capture_lookup.get_capture_record_page(
        db,
        original,
        after_capture_id=after_capture_id,
        limit=page_limit + 1,
    )
    has_more = len(selections) > page_limit
    selections = selections[:page_limit]
    records = [
        (
            entry_for_selection(item, original_url=original),
            SimpleNamespace(
                http_status=getattr(item.capture, "http_status", None),
                replay_mime=item.response_content_type,
            ),
        )
        for item in selections
    ]
    return {
        "mementos": [entry for entry, _capture in records],
        "cdxj_mementos": records,
        "has_more": has_more,
        "source": "get_captures",
    }


def timegate_memento(db: Session, url: str, *, target_second: int | None) -> dict[str, object] | None:
    original = canonical_wire_url(url)
    selected = capture_lookup.nearest_get_capture(db, original, target_second)
    return entry_for_selection(selected, original_url=original) if selected is not None else None


def entry_for_selection(
    selection: capture_lookup.ReplaySelection,
    *,
    original_url: str,
) -> dict[str, object]:
    return timemap_entry(
        capture_id=int(selection.capture.id),
        capture_second=selection.capture_second,
        original_url=original_url,
    )


def _timemap_after_capture_id(after: tuple[int, int] | None) -> int | None:
    if after is None:
        return None
    timestamp, capture_id = after
    try:
        parts = unpack_capture_id(capture_id)
        actual_timestamp = capture_lookup.capture_second(capture_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid timemap cursor") from exc
    if (
        parts.generator_slot != CAPTURE_GENERATOR_SLOT
        or actual_timestamp != timestamp
    ):
        raise ValueError("invalid timemap cursor")
    return capture_id


__all__ = [
    "entry_for_selection",
    "timegate_memento",
    "timemap_page_records",
]
