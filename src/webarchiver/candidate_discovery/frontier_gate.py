"""Apex admission gate with a short-TTL resolution cache (design §7).

Apex resolution (hostname -> (id, status)) is the hottest repeated read on the
discovery path: every extracted link consults it. Entries are plain values,
bucketed by trial schema (trial staging clones ``apex_domains`` with different
ids) and expire after ``_TTL_SECONDS``, so an operator pause/ban propagates
within one TTL. Cached ids are used only for admission checks and in-memory
training bookkeeping — never written to the database — so an id observed from
a transaction that later rolls back cannot become a foreign-key ghost. The
crawl-time freeze gate does not rely on this cache: sweep refill and fast-lane
revalidation re-read apex status directly.
"""

from __future__ import annotations

import time
from threading import RLock
from typing import Any

from webarchiver.db.session import current_trial_schema
from webarchiver.scheduler.domain_identity import extract_apex_domain

_TTL_SECONDS = 60.0
_MAX_ENTRIES = 100_000
_CACHE: dict[tuple[str, str], tuple[float, int, str]] = {}
_LOCK = RLock()
_now = time.monotonic


def eligible_for_frontier(ctx: Any, url: str) -> bool:
    apex = extract_apex_domain(url)
    if not apex:
        return False
    resolved = _resolve(ctx, url, apex)
    if resolved is None:  # unresolvable: fail open, admission is best-effort
        return True
    _, status = resolved
    return status not in {"banned", "paused"}


def apex_domain_id(ctx: Any, url: str) -> int | None:
    apex = extract_apex_domain(url)
    if not apex:
        return None
    resolved = _resolve(ctx, url, apex)
    return resolved[0] if resolved else None


def apex_resolution_cache_info() -> dict[str, object]:
    with _LOCK:
        return {
            "profile": "webarchiver-apex-resolution-cache-v1",
            "scope": "single_process_memory",
            "ttl_seconds": _TTL_SECONDS,
            "cached_entries": len(_CACHE),
        }


def clear_apex_resolution_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def _resolve(ctx: Any, url: str, apex: str) -> tuple[int, str] | None:
    bucket = current_trial_schema() or "public"
    key = (bucket, apex)
    now = _now()
    with _LOCK:
        cached = _CACHE.get(key)
    if cached is not None and cached[0] > now:
        return cached[1], cached[2]
    if not hasattr(ctx, "get_or_create_apex_domain"):
        return None
    try:
        row = ctx.get_or_create_apex_domain(url)
    except Exception:
        return None
    row_id = getattr(row, "id", None)
    if not isinstance(row_id, int):
        return None
    status = str(getattr(row, "status", "active") or "active").strip().lower()
    with _LOCK:
        if len(_CACHE) >= _MAX_ENTRIES:
            _CACHE.clear()
        _CACHE[key] = (now + _TTL_SECONDS, row_id, status)
    return row_id, status
