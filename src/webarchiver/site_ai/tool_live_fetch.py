"""Bounded live-fetch exploration for the site-AI SELECT phase.

When an apex has no stored evidence yet (live evaluation / bootstrap), the
select-phase agent may fetch a small, rate-limited set of pages itself. Every
fetch lands through the real capture channel — ``get_urls`` + ``artifacts`` +
``get_captures`` with real timestamps — so induction and all downstream
deterministic gates keep operating on stored captures only. The tool is an
evidence *producer*; it never bypasses the stored-evidence contract.

Fail-closed boundaries:

- disabled unless ``WEBARCHIVER_SITE_AI_LIVE_EXPLORE=1`` (set per evaluation);
- same-apex URLs only (registrable-domain match against the tool context);
- a durable fetch budget counted from the database (``get_captures`` rows for
  the apex), so restarts and fresh sessions cannot re-arm it;
- a minimum interval between live fetches (politeness floor).

HTTP(S) proxy comes from the standard environment variables, which the
benchmark harness sets for the whole evaluation.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

LIVE_EXPLORE_ENV = "WEBARCHIVER_SITE_AI_LIVE_EXPLORE"
LIVE_MAX_FETCHES_ENV = "WEBARCHIVER_SITE_AI_LIVE_MAX_FETCHES"
LIVE_MIN_INTERVAL_ENV = "WEBARCHIVER_SITE_AI_LIVE_MIN_INTERVAL_SECONDS"
DEFAULT_LIVE_MAX_FETCHES = 40
DEFAULT_LIVE_MIN_INTERVAL_SECONDS = 2.0
_BODY_HEAD_CHARS = 1200
_URL_CHARS = 500

_throttle_lock = threading.Lock()
_last_fetch_monotonic: float | None = None


def live_explore_enabled(env: dict[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return str(source.get(LIVE_EXPLORE_ENV, "")).strip() == "1"


def live_fetch_budget(env: dict[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    raw = str(source.get(LIVE_MAX_FETCHES_ENV, "")).strip()
    try:
        value = int(raw) if raw else DEFAULT_LIVE_MAX_FETCHES
    except ValueError:
        return DEFAULT_LIVE_MAX_FETCHES
    return value if value > 0 else DEFAULT_LIVE_MAX_FETCHES


def live_min_interval_seconds(env: dict[str, str] | None = None) -> float:
    source = os.environ if env is None else env
    raw = str(source.get(LIVE_MIN_INTERVAL_ENV, "")).strip()
    try:
        value = float(raw) if raw else DEFAULT_LIVE_MIN_INTERVAL_SECONDS
    except ValueError:
        return DEFAULT_LIVE_MIN_INTERVAL_SECONDS
    return value if value >= 0 else DEFAULT_LIVE_MIN_INTERVAL_SECONDS


def _proxy_from_env() -> str | None:
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return None


def _apex_capture_count(context: Any) -> int:
    from webarchiver.db.models import FullDomain, GetCapture, GetUrl

    # Budget counts every live-era row, including superseded (soft-deleted)
    # ones, so re-fetching one URL cannot recycle budget.
    return (
        context.db.query(GetCapture)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .count()
    )


def _supersede_previous_live_captures(context: Any, url_id: int) -> int:
    """Exploration re-fetches refresh the URL's view instead of archiving
    versions: soft-delete this URL's earlier live captures (script_id=0) so
    induction and historical validation see exactly one DOM per URL."""
    from webarchiver.db.models import GetCapture

    superseded = 0
    rows = (
        context.db.query(GetCapture)
        .filter(
            GetCapture.url_id == url_id,
            GetCapture.script_id == 0,
            GetCapture.is_deleted.is_(False),
        )
        .all()
    )
    for row in rows:
        row.is_deleted = True
        superseded += 1
    return superseded


def _same_apex(url: str, apex_hostname: str) -> bool:
    from webarchiver.scheduler.domain_identity import extract_domain_parts

    apex, _subdomain = extract_domain_parts(url)
    return bool(apex) and apex == apex_hostname


def _throttle(min_interval: float) -> None:
    global _last_fetch_monotonic
    with _throttle_lock:
        now = time.monotonic()
        if _last_fetch_monotonic is not None:
            wait = min_interval - (now - _last_fetch_monotonic)
            if wait > 0:
                time.sleep(wait)
        _last_fetch_monotonic = time.monotonic()


def _title_of(html: str | None) -> str | None:
    if not html:
        return None
    lowered = html.casefold()
    start = lowered.find("<title")
    if start < 0:
        return None
    open_end = lowered.find(">", start)
    close = lowered.find("</title", open_end)
    if open_end < 0 or close < 0:
        return None
    return html[open_end + 1 : close].strip()[:300] or None


def _decoded_body_head(capture_result: Any) -> str:
    text = capture_result.html or capture_result.text_content
    if text is None and capture_result.raw_bytes is not None:
        text = capture_result.raw_bytes[: _BODY_HEAD_CHARS * 4].decode("utf-8", "replace")
    return (text or "")[:_BODY_HEAD_CHARS]


def fetch_live_url(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Fetch one same-apex URL live and store it through the real capture channel."""
    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}
    url = str(arguments.get("url") or "").strip()
    transport = str(arguments.get("transport") or "http").strip().lower()
    if not url.startswith(("http://", "https://")):
        return {"status": "error", "error": "invalid_url", "url": url[:_URL_CHARS]}
    if transport not in {"http", "browser"}:
        return {"status": "error", "error": "invalid_transport", "transport": transport[:40]}
    if not _same_apex(url, context.apex_hostname):
        return {
            "status": "error",
            "error": "url_outside_apex",
            "apex_hostname": context.apex_hostname,
            "url": url[:_URL_CHARS],
        }
    budget = live_fetch_budget()
    used = _apex_capture_count(context)
    if used >= budget:
        return {
            "status": "error",
            "error": "live_fetch_budget_exhausted",
            "budget": {"used": used, "limit": budget},
        }

    proxy = _proxy_from_env()
    _throttle(live_min_interval_seconds())
    started_at = datetime.now(UTC)
    try:
        if transport == "browser":
            from webarchiver.capture.playwright_capture import capture_with_playwright

            capture_result = capture_with_playwright(
                url,
                proxy=proxy,
                fallback_to_requests=False,
            )
        else:
            from webarchiver.capture.requests_capture import fetch_url

            capture_result = fetch_url(url, proxy=proxy)
    except Exception as exc:
        capture_result = None
        fetch_error = f"{type(exc).__name__}: {str(exc)[:200]}"
    else:
        fetch_error = None
    finished_at = datetime.now(UTC)

    from webarchiver.db.enums import CaptureStatus, TriggerType
    from webarchiver.db.codebooks import content_type_codes
    from webarchiver.db.models import GetCapture
    from webarchiver.storage.shared import get_or_create_url, store_artifact

    try:
        url_row = get_or_create_url(context.db, url)
        superseded = _supersede_previous_live_captures(context, int(url_row.id))
        artifact = None
        content_type = None
        http_status = None
        final_url = None
        if capture_result is not None:
            content_type = capture_result.content_type
            http_status = capture_result.status_code
            final_url = capture_result.final_url or url
            body = capture_result.raw_bytes
            if body is None and capture_result.html is not None:
                body = capture_result.html.encode("utf-8", errors="surrogateescape")
            if body is None and capture_result.text_content is not None:
                body = capture_result.text_content.encode("utf-8", errors="surrogateescape")
            if body:
                artifact = store_artifact(context.db, body, content_type or "application/octet-stream")
        succeeded = (
            capture_result is not None
            and isinstance(http_status, int)
            and 200 <= http_status < 300
            and artifact is not None
        )
        capture = GetCapture(
            url_id=url_row.id,
            script_id=0,
            artifact_id=artifact.id if artifact is not None else None,
            trigger_type=TriggerType.MANUAL,
            status=CaptureStatus.COMPLETED if succeeded else CaptureStatus.FAILED,
            http_status=http_status,
            content_type_code=(
                content_type_codes.get_or_create(context.db, content_type)
                if content_type
                else None
            ),
            final_url=final_url,
            started_at=started_at,
            finished_at=finished_at,
        )
        context.db.add(capture)
        context.db.flush()
        url_row.last_capture_id = capture.id
        url_row.last_http_status = http_status
        url_row.last_attempted_at = finished_at
        if succeeded:
            url_row.last_success_at = finished_at
            url_row.consecutive_failures = 0
        else:
            url_row.consecutive_failures = int(url_row.consecutive_failures or 0) + 1
            url_row.last_error_kind = (fetch_error or f"http_{http_status}")[:64]
        context.db.commit()
    except Exception:
        context.db.rollback()
        raise

    payload: dict[str, object] = {
        "status": "ok" if succeeded else "fetch_failed",
        "capture_id": int(capture.id),
        "url_id": int(url_row.id),
        "transport": transport,
        "http_status": http_status,
        "content_type": (content_type or "")[:100] or None,
        "final_url": (final_url or "")[:_URL_CHARS] or None,
        "stored_artifact": artifact is not None,
        **({"artifact_id": int(artifact.id)} if artifact is not None else {}),
        "fetched_at": finished_at.isoformat(),
        **({"superseded_previous_captures": superseded} if superseded else {}),
        "budget": {"used": used + 1, "limit": budget},
    }
    if capture_result is not None:
        title = _title_of(capture_result.html)
        if title:
            payload["title"] = title
        body_head = _decoded_body_head(capture_result)
        if body_head:
            payload["body_head"] = body_head
        payload["body_bytes"] = (
            len(capture_result.raw_bytes)
            if capture_result.raw_bytes is not None
            else len((capture_result.html or "").encode("utf-8", errors="surrogateescape"))
        )
    if fetch_error:
        payload["error"] = fetch_error
    return payload


__all__ = [
    "DEFAULT_LIVE_MAX_FETCHES",
    "DEFAULT_LIVE_MIN_INTERVAL_SECONDS",
    "LIVE_EXPLORE_ENV",
    "LIVE_MAX_FETCHES_ENV",
    "LIVE_MIN_INTERVAL_ENV",
    "fetch_live_url",
    "live_explore_enabled",
    "live_fetch_budget",
    "live_min_interval_seconds",
]
