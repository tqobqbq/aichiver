from __future__ import annotations

from typing import Any

from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY
from webarchiver.scheduler.robots import evaluate_robots_policy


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
    if status in {"banned", "paused"}:
        return False
    if DEFAULT_FRONTIER_STRATEGY.robots_policy.get("respect_allow_disallow") is not True:
        return True
    notes = getattr(row, "notes_json", None)
    if not isinstance(notes, dict):
        return True
    robots_body = notes.get("robots_txt_body")
    if not isinstance(robots_body, str) or not robots_body.strip():
        return True
    return evaluate_robots_policy(url, robots_body).allowed


def apex_domain_id(ctx: Any, url: str) -> int | None:
    try:
        row = ctx.get_or_create_apex_domain(url)
    except Exception:
        return None
    row_id = getattr(row, "id", None)
    return row_id if isinstance(row_id, int) else None
