from __future__ import annotations

from datetime import UTC, datetime, timedelta

from webarchiver.db.enums import PageType


def next_recrawl_time(page_type: PageType, changed: bool) -> datetime:
    now = datetime.now(UTC)
    if page_type.name in {"THREAD", "ARTICLE"}:
        return now + timedelta(hours=12 if changed else 48)
    if page_type.name in {"LISTING", "TAG", "AUTHOR"}:
        return now + timedelta(hours=6 if changed else 24)
    return now + timedelta(days=7 if not changed else 2)
