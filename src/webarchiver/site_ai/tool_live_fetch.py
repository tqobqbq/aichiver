"""Live-fetch exploration and anonymous network routes for an autonomous build.

When an apex has no stored evidence yet (live evaluation / bootstrap), the
build agent may fetch pages itself. Every
fetch lands through the real capture channel — ``get_urls`` + ``artifacts`` +
``get_captures`` with real timestamps — so induction and all downstream
deterministic gates keep operating on stored captures only. The tool is an
evidence *producer*; it never bypasses the stored-evidence contract.

Network routes are intentionally opaque to the model. ``list_fetch_routes``
exposes direct access, automatic pool selection, and stable anonymous endpoint
handles without returning proxy URLs, hosts, ports, labels, or credentials.
``fetch_live_url`` resolves the selected handle server-side and records the
chosen ``proxy_endpoint_id`` on the capture.

Exploration is disabled unless ``WEBARCHIVER_SITE_AI_LIVE_EXPLORE=1``. There is
no default fetch-count or pacing limit; deployments may set the environment
controls when they explicitly need one. Cross-origin HTTP(S) URLs are accepted
so an agent can inspect public API and media origins discovered while
understanding a site.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, text

from webarchiver.capture.network_policy import (
    NetworkTargetBlocked,
    require_public_http_url,
)
from webarchiver.db.session import ensure_savepoint_parent_transaction
from webarchiver.replay.urlkey_index import (
    ReplayUrlkeyIndexPersistenceError,
    lock_capture_replay_settlement,
    replay_urlkey_capture_index_is_persisted,
    upsert_replay_urlkey_capture_index,
)

LIVE_EXPLORE_ENV = "WEBARCHIVER_SITE_AI_LIVE_EXPLORE"
LIVE_MAX_FETCHES_ENV = "WEBARCHIVER_SITE_AI_LIVE_MAX_FETCHES"
LIVE_MIN_INTERVAL_ENV = "WEBARCHIVER_SITE_AI_LIVE_MIN_INTERVAL_SECONDS"
DEFAULT_LIVE_MAX_FETCHES: int | None = None
DEFAULT_LIVE_MIN_INTERVAL_SECONDS = 0.0
DIRECT_FETCH_ROUTE_ID = "direct"
AUTO_POOL_FETCH_ROUTE_ID = "pool:auto"
DEFAULT_FETCH_ROUTE_ID = AUTO_POOL_FETCH_ROUTE_ID
_BODY_HEAD_CHARS = 1200
_URL_CHARS = 500
_OPAQUE_ROUTE_TOKEN_CHARS = 20
_ROUTE_TOKEN_KEY = secrets.token_bytes(32)
_VALID_TRANSPORTS = frozenset({"http", "browser"})
# These statuses indicate that the selected route itself is the likely
# failure surface. Other HTTP responses still prove that the request reached
# the target and must not poison a shared proxy's health.
_ROUTE_BLOCK_STATUSES = frozenset({403, 407, 429})
_MAX_LIVE_SUPERSEDE_ROWS = 256

_throttle_lock = threading.Lock()
_last_fetch_monotonic: float | None = None


@dataclass(slots=True)
class _ResolvedFetchRoute:
    route_id: str
    proxy_url: str | None = None
    proxy_endpoint_id: int | None = None
    pool: Any | None = None
    session_store: Any | None = None
    session_state: Any | None = None


def live_explore_enabled(env: dict[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return str(source.get(LIVE_EXPLORE_ENV, "")).strip() == "1"


def live_fetch_budget(env: dict[str, str] | None = None) -> int | None:
    source = os.environ if env is None else env
    raw = str(source.get(LIVE_MAX_FETCHES_ENV, "")).strip()
    if not raw or raw.casefold() in {"0", "none", "unlimited", "infinite"}:
        return None
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_LIVE_MAX_FETCHES
    return value if value > 0 else None


def live_min_interval_seconds(env: dict[str, str] | None = None) -> float:
    source = os.environ if env is None else env
    raw = str(source.get(LIVE_MIN_INTERVAL_ENV, "")).strip()
    try:
        value = float(raw) if raw else DEFAULT_LIVE_MIN_INTERVAL_SECONDS
    except ValueError:
        return DEFAULT_LIVE_MIN_INTERVAL_SECONDS
    return value if value >= 0 else DEFAULT_LIVE_MIN_INTERVAL_SECONDS


def _apex_capture_count(context: Any) -> int:
    from webarchiver.db.models import ApexDomain

    apex = (
        context.db.query(ApexDomain)
        .filter(ApexDomain.id == int(context.apex_domain_id))
        .one_or_none()
    )
    return len({
        int(item)
        for item in ((apex.notes_json or {}).get("site_ai_live_capture_ids", []) if apex else [])
        if isinstance(item, int) and not isinstance(item, bool)
    })


def _live_fetch_budget_payload(
    context: Any,
    *,
    used: int | None = None,
) -> dict[str, int | None]:
    """Return model-safe exploration budget telemetry without route material."""

    limit = live_fetch_budget()
    consumed = _apex_capture_count(context) if used is None else max(0, int(used))
    return {
        "used": consumed,
        "limit": limit,
        "remaining": None if limit is None else max(0, limit - consumed),
    }


def _supersede_previous_live_captures(context: Any, url_id: int) -> int:
    """Exploration re-fetches refresh the URL's view instead of archiving
    versions: soft-delete this URL's earlier live captures (script_id=0) so
    induction and historical validation see exactly one DOM per URL."""
    from webarchiver.db.enums import TriggerType
    from webarchiver.db.models import GetCapture, GetUrl, ReplayUrlkeyCaptureIndex

    bind = context.db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    url_query = context.db.query(GetUrl).filter(GetUrl.id == url_id)
    if dialect == "sqlite":
        context.db.execute(
            text("UPDATE get_urls SET id = id WHERE id = :url_id"),
            {"url_id": url_id},
        )
    else:
        url_query = url_query.with_for_update()
    url_row = url_query.one_or_none()
    if url_row is None:
        raise ReplayUrlkeyIndexPersistenceError(
            "live capture supersession lost its URL identity"
        )

    capture_ids = tuple(
        int(capture_id)
        for (capture_id,) in (
            context.db.query(GetCapture.id)
            .filter(
                GetCapture.url_id == url_id,
                GetCapture.script_id == 0,
                GetCapture.trigger_type == TriggerType.MANUAL,
                GetCapture.is_deleted.is_(False),
            )
            .order_by(GetCapture.id.asc())
            .limit(_MAX_LIVE_SUPERSEDE_ROWS + 1)
            .all()
        )
    )
    if not capture_ids:
        return 0
    if len(capture_ids) > _MAX_LIVE_SUPERSEDE_ROWS:
        raise ReplayUrlkeyIndexPersistenceError(
            "live capture supersession exceeds its row limit"
        )
    captures, replays = lock_capture_replay_settlement(
        context.db,
        capture_kind="get",
        capture_ids=capture_ids,
        max_rows=_MAX_LIVE_SUPERSEDE_ROWS,
        exclusive=True,
    )
    if {int(row.id) for row in captures} != set(capture_ids) or {
        int(row.capture_id) for row in replays
    } != set(capture_ids):
        raise ReplayUrlkeyIndexPersistenceError(
            "live capture supersession found an incomplete Replay identity set"
        )
    deleted_replays = context.db.query(ReplayUrlkeyCaptureIndex).filter(
        ReplayUrlkeyCaptureIndex.capture_kind == "get",
        ReplayUrlkeyCaptureIndex.capture_id.in_(capture_ids),
    ).delete(synchronize_session="fetch")
    if deleted_replays != len(capture_ids):
        raise ReplayUrlkeyIndexPersistenceError(
            "live capture supersession found an incomplete Replay identity set"
        )
    superseded_at = datetime.now(UTC)
    updated = (
        context.db.query(GetCapture)
        .filter(
            GetCapture.id.in_(capture_ids),
            GetCapture.is_deleted.is_(False),
        )
        .update(
            {
                GetCapture.is_deleted: True,
                GetCapture.deleted_at: superseded_at,
                GetCapture.updated_at: superseded_at,
            },
            synchronize_session="fetch",
        )
    )
    if updated != len(capture_ids):
        raise ReplayUrlkeyIndexPersistenceError(
            "live capture supersession changed an unexpected number of rows"
        )
    return int(updated)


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


def _opaque_route_id(proxy_endpoint_id: int, proxy_url: str) -> str:
    material = f"webarchiver-site-ai-route-v1\0{proxy_endpoint_id}\0{proxy_url}".encode(
        "utf-8", errors="surrogateescape"
    )
    digest = hmac.new(_ROUTE_TOKEN_KEY, material, hashlib.sha256).hexdigest()
    return f"pool:{digest[:_OPAQUE_ROUTE_TOKEN_CHARS]}"


def _safe_route_id_for_output(route_id: str) -> str:
    if route_id in {DIRECT_FETCH_ROUTE_ID, AUTO_POOL_FETCH_ROUTE_ID}:
        return route_id
    prefix = "pool:"
    token = route_id[len(prefix) :] if route_id.startswith(prefix) else ""
    if len(token) == _OPAQUE_ROUTE_TOKEN_CHARS and all(
        character in "0123456789abcdef" for character in token
    ):
        return route_id
    return "unrecognized"


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _endpoint_availability(row: Any, *, pool_enabled: bool, now: datetime) -> tuple[bool, str]:
    if not pool_enabled:
        return False, "pool_disabled"
    if bool(row.is_deleted):
        return False, "deleted"
    if not bool(row.enabled):
        return False, "disabled"
    if str(row.health or "").casefold() == "dead":
        return False, "dead"
    cooldown_until = _as_utc(row.cooldown_until)
    if cooldown_until is not None and cooldown_until > now:
        return False, "cooldown"
    return True, "ready"


def _proxy_rows(context: Any) -> list[Any]:
    from webarchiver.db.models import ProxyEndpoint

    return (
        context.db.query(ProxyEndpoint)
        .filter(ProxyEndpoint.is_deleted.is_(False))
        .order_by(ProxyEndpoint.id.asc())
        .all()
    )


def _successful_route_observations(context: Any) -> dict[int | None, int]:
    """Count successful stored captures by anonymous network-route class."""
    from webarchiver.db.models import FullDomain, GetCapture, GetUrl

    rows = (
        context.db.query(GetCapture.proxy_endpoint_id, func.count(GetCapture.id))
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == int(context.apex_domain_id),
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
        )
        .group_by(GetCapture.proxy_endpoint_id)
        .all()
    )
    return {
        (int(endpoint_id) if endpoint_id is not None else None): int(count or 0)
        for endpoint_id, count in rows
    }


def list_fetch_routes(context: Any, _arguments: dict[str, object] | None = None) -> dict[str, object]:
    """List usable network routes without revealing proxy endpoint material."""
    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}

    from webarchiver.settings import get_settings

    settings = get_settings()
    now = datetime.now(UTC)
    rows = _proxy_rows(context)
    observations = _successful_route_observations(context)
    endpoint_routes: list[dict[str, object]] = []
    available_count = 0
    for row in rows:
        available, availability = _endpoint_availability(
            row,
            pool_enabled=bool(settings.proxy_pool_enabled),
            now=now,
        )
        if available:
            available_count += 1
        endpoint_routes.append(
            {
                "route_id": _opaque_route_id(int(row.id), str(row.proxy_url)),
                "kind": "proxy_endpoint",
                "available": available,
                "availability": availability,
                "health": str(row.health or "unknown")[:32],
                "success_count": int(row.success_count or 0),
                "failure_count": int(row.failure_count or 0),
                "observed_apex_success_count": int(observations.get(int(row.id), 0)),
            }
        )

    auto_available = bool(settings.proxy_pool_enabled) and available_count > 0
    direct_successes = int(observations.get(None, 0))
    pool_successes = sum(
        count for endpoint_id, count in observations.items() if endpoint_id is not None
    )
    default_route_id = AUTO_POOL_FETCH_ROUTE_ID if auto_available else DIRECT_FETCH_ROUTE_ID
    recommended_route_id = (
        DIRECT_FETCH_ROUTE_ID
        if direct_successes > pool_successes
        else AUTO_POOL_FETCH_ROUTE_ID
        if auto_available
        else DIRECT_FETCH_ROUTE_ID
    )
    direct_route = {
        "route_id": DIRECT_FETCH_ROUTE_ID,
        "kind": "direct",
        "available": True,
        "availability": "unprobed" if direct_successes == 0 else "observed_success",
        "observed_apex_success_count": direct_successes,
    }
    auto_route = {
        "route_id": AUTO_POOL_FETCH_ROUTE_ID,
        "kind": "proxy_pool_auto",
        "available": auto_available,
        "availability": (
            "observed_success"
            if auto_available and pool_successes > 0
            else "ready"
            if auto_available
            else "pool_disabled"
            if not settings.proxy_pool_enabled
            else "no_available_endpoints"
        ),
        "available_endpoint_count": available_count,
        "endpoint_count": len(rows),
        "observed_apex_success_count": pool_successes,
    }
    primary = auto_route if recommended_route_id == AUTO_POOL_FETCH_ROUTE_ID else direct_route
    secondary = direct_route if primary is auto_route else auto_route
    routes: list[dict[str, object]] = [primary, secondary, *endpoint_routes]
    return {
        "status": "ok",
        "default_route_id": default_route_id,
        "recommended_route_id": recommended_route_id,
        "budget": _live_fetch_budget_payload(context),
        "probe_guidance": (
            "Representative success can justify reusing a route for similar requests. "
            "On connect, timeout, TLS, or blocking failure, retry through another available route."
        ),
        "routes": routes,
    }


def _resolve_fetch_route(context: Any, route_id: str) -> tuple[_ResolvedFetchRoute | None, dict[str, object] | None]:
    normalized = route_id.strip() or DEFAULT_FETCH_ROUTE_ID
    if normalized == DIRECT_FETCH_ROUTE_ID:
        return _ResolvedFetchRoute(route_id=DIRECT_FETCH_ROUTE_ID), None

    from webarchiver.capture.escalation.proxy_pool import ProxyPool
    from webarchiver.capture.escalation.session import ApexSessionStore
    from webarchiver.settings import get_settings

    settings = get_settings()
    if not settings.proxy_pool_enabled:
        return None, {
            "status": "error",
            "error": "fetch_route_unavailable",
            "route_id": _safe_route_id_for_output(normalized),
            "reason": "pool_disabled",
        }

    pool = ProxyPool(context.db, settings)
    store = ApexSessionStore(context.db)
    state = store.load(int(context.apex_domain_id))
    if normalized != AUTO_POOL_FETCH_ROUTE_ID:
        matching = next(
            (
                row
                for row in _proxy_rows(context)
                if _opaque_route_id(int(row.id), str(row.proxy_url)) == normalized
            ),
            None,
        )
        if matching is None:
            return None, {
                "status": "error",
                "error": "unknown_fetch_route",
                "route_id": _safe_route_id_for_output(normalized),
            }
        available, reason = _endpoint_availability(
            matching,
            pool_enabled=True,
            now=datetime.now(UTC),
        )
        if not available:
            return None, {
                "status": "error",
                "error": "fetch_route_unavailable",
                "route_id": _safe_route_id_for_output(normalized),
                "reason": reason,
            }
        state.sticky_proxy_id = int(matching.id)

    candidate = pool.select_for_apex(state)
    if candidate is None or (
        normalized != AUTO_POOL_FETCH_ROUTE_ID
        and _opaque_route_id(candidate.id, candidate.proxy_url) != normalized
    ):
        return None, {
            "status": "error",
            "error": "fetch_route_unavailable",
            "route_id": _safe_route_id_for_output(normalized),
            "reason": "no_available_endpoints",
        }
    resolved_id = (
        AUTO_POOL_FETCH_ROUTE_ID
        if normalized == AUTO_POOL_FETCH_ROUTE_ID
        else _opaque_route_id(candidate.id, candidate.proxy_url)
    )
    return (
        _ResolvedFetchRoute(
            route_id=resolved_id,
            proxy_url=candidate.proxy_url,
            proxy_endpoint_id=int(candidate.id),
            pool=pool,
            session_store=store,
            session_state=state,
        ),
        None,
    )


def fetch_live_url(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Fetch one HTTP(S) URL through a selected anonymous network route."""
    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}
    url = str(arguments.get("url") or "").strip()
    transport = str(arguments.get("transport") or "http").strip().lower()
    route_id = str(arguments.get("route_id") or DEFAULT_FETCH_ROUTE_ID).strip()
    try:
        require_public_http_url(url)
    except NetworkTargetBlocked as exc:
        return _network_target_error(exc)
    if transport not in _VALID_TRANSPORTS:
        return {
            "status": "error",
            "error": "invalid_transport",
            "transport": transport[:40],
        }
    budget = _live_fetch_budget_payload(context)
    used = int(budget["used"] or 0)
    limit = budget["limit"]
    if limit is not None and used >= limit:
        return {
            "status": "error",
            "error": "live_fetch_budget_exhausted",
            "budget": budget,
        }

    route, route_error = _resolve_fetch_route(context, route_id)
    if route_error is not None:
        return route_error
    assert route is not None

    _throttle(live_min_interval_seconds())
    started_at = datetime.now(UTC)
    try:
        if transport == "browser":
            from webarchiver.capture.playwright_capture import capture_with_playwright

            browser_kwargs: dict[str, object] = {
                "proxy": route.proxy_url,
                "fallback_to_requests": False,
                "url_validator": require_public_http_url,
            }
            if route.proxy_endpoint_id is None:
                browser_kwargs["ignore_capture_proxy"] = True
            capture_result = capture_with_playwright(url, **browser_kwargs)
        else:
            from webarchiver.capture.requests_capture import fetch_url

            fetch_kwargs: dict[str, object] = {
                "proxy": route.proxy_url,
                "url_validator": require_public_http_url,
            }
            if route.proxy_endpoint_id is None:
                fetch_kwargs.update(trust_env=False, ignore_capture_proxy=True)
            capture_result = fetch_url(url, **fetch_kwargs)
        require_public_http_url(capture_result.final_url or url)
    except NetworkTargetBlocked as exc:
        # Redirect targets are screened by an HTTP request hook or browser
        # routing and checked again before persistence. This does not pin the
        # transport's DNS answer; the network layer must enforce egress policy.
        # Never echo a target or resolved route: either may contain credentials.
        return _network_target_error(exc)
    except Exception as exc:
        capture_result = None
        # Exception messages may contain the resolved proxy URL. Keep route
        # output credential-safe while preserving the actionable error kind.
        fetch_error = type(exc).__name__
    else:
        fetch_error = None
    finished_at = datetime.now(UTC)

    from webarchiver.db.enums import CaptureStatus, TriggerType
    from webarchiver.db.codebooks import content_type_codes
    from webarchiver.db.models import GetCapture
    from webarchiver.storage.shared import get_or_create_url, store_artifact

    try:
        # SQLite's driver needs a physical root transaction before any shared
        # get-or-create helper can open and release its conflict savepoint.
        ensure_savepoint_parent_transaction(context.db)
        url_row = get_or_create_url(context.db, url)
        artifact = None
        content_type = None
        http_status = None
        # A transport exception has no response URL, but the attempted public
        # request URL is still the authoritative capture URL. Keeping it here
        # lets failed captures receive the same strict Replay identity as
        # successful responses instead of creating orphan Capture rows.
        final_url = url
        if capture_result is not None:
            content_type = capture_result.content_type
            http_status = capture_result.status_code
            final_url = capture_result.final_url or url
            body = capture_result.raw_bytes
            if body is None and capture_result.html is not None:
                body = capture_result.html.encode("utf-8", errors="surrogateescape")
            if body is None and capture_result.text_content is not None:
                body = capture_result.text_content.encode("utf-8", errors="surrogateescape")
            if body is not None:
                artifact = store_artifact(context.db, body, content_type or "application/octet-stream")
        succeeded = (
            capture_result is not None
            and isinstance(http_status, int)
            and 200 <= http_status < 300
            and artifact is not None
        )
        # A failed refresh must not discard the last useful exploration
        # capture. The next successful refresh supersedes all older MANUAL
        # attempts for this URL, including intervening failures.
        superseded = (
            _supersede_previous_live_captures(context, int(url_row.id))
            if succeeded
            else 0
        )
        capture = GetCapture(
            url_id=url_row.id,
            script_id=0,
            artifact_id=artifact.id if artifact is not None else None,
            proxy_endpoint_id=route.proxy_endpoint_id,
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
        upsert_replay_urlkey_capture_index(
            context.db,
            capture_kind="get",
            capture_id=int(capture.id),
        )
        from webarchiver.db.models import ApexDomain

        apex_row = (
            context.db.query(ApexDomain)
            .populate_existing()
            .filter(ApexDomain.id == int(context.apex_domain_id))
            .with_for_update()
            .one_or_none()
        )
        if apex_row is not None:
            notes = dict(apex_row.notes_json or {})
            capture_ids = [
                int(item)
                for item in notes.get("site_ai_live_capture_ids", [])
                if isinstance(item, int) and not isinstance(item, bool)
            ]
            if int(capture.id) not in capture_ids:
                capture_ids.append(int(capture.id))
            notes["site_ai_live_capture_ids"] = capture_ids
            apex_row.notes_json = notes
        if route.proxy_endpoint_id is not None:
            route_response_ok = _route_response_ok(capture_result, http_status)
            reporter = (
                route.pool.report_success
                if route_response_ok
                else route.pool.report_failure
            )
            reporter(route.proxy_endpoint_id, now=finished_at)
            route.session_store.save(route.session_state)
        url_row.last_http_status = http_status
        url_row.last_attempted_at = finished_at
        if succeeded:
            url_row.last_capture_id = capture.id
            url_row.last_success_at = finished_at
            url_row.last_error_kind = None
            url_row.consecutive_failures = 0
        else:
            url_row.consecutive_failures = int(url_row.consecutive_failures or 0) + 1
            url_row.last_error_kind = (fetch_error or f"http_{http_status}")[:64]
        if not replay_urlkey_capture_index_is_persisted(
            context.db,
            capture_kind="get",
            capture_id=int(capture.id),
            expected_url_id=int(url_row.id),
            expected_url=url,
        ):
            raise ReplayUrlkeyIndexPersistenceError(
                f"live fetch capture is missing its Replay identity: get:{int(capture.id)}"
            )
        context.db.commit()
    except Exception:
        context.db.rollback()
        raise

    payload: dict[str, object] = {
        "status": "ok" if succeeded else "fetch_failed",
        "capture_id": int(capture.id),
        "url_id": int(url_row.id),
        "transport": transport,
        "route_id": route.route_id,
        "http_status": http_status,
        "content_type": (content_type or "")[:100] or None,
        "final_url": (final_url or "")[:_URL_CHARS] or None,
        "stored_artifact": artifact is not None,
        **({"artifact_id": int(artifact.id)} if artifact is not None else {}),
        "fetched_at": finished_at.isoformat(),
        **({"superseded_previous_captures": superseded} if superseded else {}),
        "budget": _live_fetch_budget_payload(context, used=used + 1),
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


def _network_target_error(exc: NetworkTargetBlocked) -> dict[str, object]:
    reason = str(exc)
    if reason == "invalid_url":
        return {"status": "error", "error": "invalid_url"}
    if reason not in {"dns_resolution_failed", "non_public_target"}:
        reason = "non_public_target"
    return {
        "status": "error",
        "error": "network_target_blocked",
        "reason": reason,
    }


def _route_response_ok(capture_result: object, http_status: object) -> bool:
    """Whether a response proves the route worked independently of capture quality."""

    return (
        capture_result is not None
        and isinstance(http_status, int)
        and not isinstance(http_status, bool)
        and http_status not in _ROUTE_BLOCK_STATUSES
    )


__all__ = [
    "AUTO_POOL_FETCH_ROUTE_ID",
    "DEFAULT_FETCH_ROUTE_ID",
    "DEFAULT_LIVE_MAX_FETCHES",
    "DEFAULT_LIVE_MIN_INTERVAL_SECONDS",
    "DIRECT_FETCH_ROUTE_ID",
    "LIVE_EXPLORE_ENV",
    "LIVE_MAX_FETCHES_ENV",
    "LIVE_MIN_INTERVAL_ENV",
    "fetch_live_url",
    "list_fetch_routes",
    "live_explore_enabled",
    "live_fetch_budget",
    "live_min_interval_seconds",
]
