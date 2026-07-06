from __future__ import annotations

from typing import Any

from webarchiver.scheduler.domain_identity import extract_apex_domain


def eligible_for_frontier(ctx: Any, url: str) -> bool:
    apex = extract_apex_domain(url)
    if not apex:
        return False
    if not hasattr(ctx, "get_or_create_apex_domain"):
        return True
    try:
        row = ctx.get_or_create_apex_domain(url)
    except Exception:
        return True
    status = str(getattr(row, "status", "active") or "active").strip().lower()
    return status not in {"banned", "paused"}


def apex_domain_id(ctx: Any, url: str) -> int | None:
    try:
        row = ctx.get_or_create_apex_domain(url)
    except Exception:
        return None
    row_id = getattr(row, "id", None)
    return row_id if isinstance(row_id, int) else None
