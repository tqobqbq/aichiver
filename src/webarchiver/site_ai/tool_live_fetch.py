"""Memory-only live-fetch exploration through anonymous network routes.

The build agent may inspect HTTP responses while creating or revising a site
package. Responses are returned as bounded observations and are never written
to URL, artifact, or capture tables. Durable archival is an explicit,
independent operation.

Network routes are intentionally opaque to the model. ``list_fetch_routes``
exposes direct access, automatic pool selection, and stable anonymous endpoint
handles without returning proxy URLs, hosts, ports, labels, or credentials.
``fetch_live_url`` resolves the selected handle server-side. Proxy health and
sticky-session state remain durable transport coordination; response content
does not.

Exploration is available by default and can be disabled explicitly with
``WEBARCHIVER_SITE_AI_LIVE_EXPLORE=0``. The tool adds no fetch-count budget or
local pacing layer. Every actual transport still consumes the mandatory
PostgreSQL global per-apex policy. Cross-origin HTTP(S) URLs are accepted so an
agent can inspect public API and media origins discovered while understanding a
site.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func

from webarchiver.capture.global_politeness import (
    RateLimitUnavailable,
    canonical_apex_hostname,
)
from webarchiver.capture.network_policy import (
    NetworkTargetBlocked,
    require_public_http_url,
)
from webarchiver.capture.politeness import apex_throttle
from webarchiver.capture.request_cost import request_cost_for_url

LIVE_EXPLORE_ENV = "WEBARCHIVER_SITE_AI_LIVE_EXPLORE"
DIRECT_FETCH_ROUTE_ID = "direct"
AUTO_POOL_FETCH_ROUTE_ID = "pool:auto"
DEFAULT_FETCH_ROUTE_ID = AUTO_POOL_FETCH_ROUTE_ID
_BODY_HEAD_CHARS = 1200
_BODY_CHUNK_MAX_CHARS = 8000
_BODY_OFFSET_MAX = 10_000_000
_BODY_QUERY_MAX_CHARS = 200
_BODY_MATCH_LIMIT_MAX = 10
_BODY_MATCH_CONTEXT_MAX_CHARS = 1000
_LIVE_RESPONSE_CACHE_MAX_ITEMS = 8
_LIVE_RESPONSE_CACHE_MAX_CHARS = 1_000_000
_LIVE_RESPONSE_HANDLE_ATTEMPTS = 8
_URL_CHARS = 500
_OPAQUE_ROUTE_TOKEN_CHARS = 20
_ROUTE_TOKEN_KEY = secrets.token_bytes(32)
_VALID_TRANSPORTS = frozenset({"http", "browser"})
# These statuses indicate that the selected route itself is the likely
# failure surface. Other HTTP responses still prove that the request reached
# the target and must not poison a shared proxy's health.
_ROUTE_BLOCK_STATUSES = frozenset({403, 407, 429})


@dataclass(slots=True)
class _ResolvedFetchRoute:
    route_id: str
    proxy_url: str | None = None
    proxy_endpoint_id: int | None = None
    pool: Any | None = None
    session_store: Any | None = None
    session_state: Any | None = None


@dataclass(frozen=True, slots=True)
class _CachedLiveResponse:
    payload: dict[str, object]
    body: str


def live_explore_enabled(env: dict[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    value = str(source.get(LIVE_EXPLORE_ENV, "")).strip().casefold()
    return value not in {"0", "false", "no", "off", "disabled"}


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


def _decoded_body_text(capture_result: Any) -> str:
    text = capture_result.html or capture_result.text_content
    if text is None and capture_result.raw_bytes is not None:
        text = capture_result.raw_bytes.decode("utf-8", "replace")
    return str(text or "")


def _body_chunk(
    text: str,
    *,
    offset: int,
    chars: int,
) -> tuple[str, int, int | None]:
    """Return one bounded, character-aligned in-memory response slice."""

    total = len(text)
    if offset >= total:
        return "", total, None
    chunk = text[offset : offset + chars]
    next_offset = offset + len(chunk)
    return chunk, total, next_offset if next_offset < total else None


def _body_arguments(
    arguments: dict[str, object],
) -> tuple[int, int, str | None, int, int] | dict[str, object]:
    raw_offset = arguments.get("body_offset", 0)
    raw_chars = arguments.get("body_chars", _BODY_HEAD_CHARS)
    raw_query = arguments.get("body_query")
    raw_match_limit = arguments.get("body_match_limit", 5)
    raw_context = arguments.get("body_match_context_chars", 300)
    if (
        isinstance(raw_offset, bool)
        or not isinstance(raw_offset, int)
        or raw_offset < 0
        or raw_offset > _BODY_OFFSET_MAX
        or isinstance(raw_chars, bool)
        or not isinstance(raw_chars, int)
        or raw_chars < 1
        or raw_chars > _BODY_CHUNK_MAX_CHARS
    ):
        return {"status": "error", "error": "invalid_body_range"}
    if raw_query is not None and (
        not isinstance(raw_query, str)
        or not raw_query
        or len(raw_query) > _BODY_QUERY_MAX_CHARS
    ):
        return {"status": "error", "error": "invalid_body_query"}
    if (
        isinstance(raw_match_limit, bool)
        or not isinstance(raw_match_limit, int)
        or not 1 <= raw_match_limit <= _BODY_MATCH_LIMIT_MAX
        or isinstance(raw_context, bool)
        or not isinstance(raw_context, int)
        or not 1 <= raw_context <= _BODY_MATCH_CONTEXT_MAX_CHARS
    ):
        return {"status": "error", "error": "invalid_body_match_range"}
    return (
        int(raw_offset),
        int(raw_chars),
        raw_query,
        int(raw_match_limit),
        int(raw_context),
    )


def _body_matches(
    text: str,
    query: str,
    *,
    limit: int,
    context_chars: int,
) -> tuple[list[dict[str, object]], bool]:
    matches: list[dict[str, object]] = []
    offset = 0
    truncated = False
    while True:
        found = text.find(query, offset)
        if found < 0:
            break
        if len(matches) >= limit:
            truncated = True
            break
        start = max(0, found - context_chars // 2)
        end = min(len(text), found + len(query) + context_chars // 2)
        matches.append(
            {
                "match_offset": found,
                "chunk_offset": start,
                "body_chunk": text[start:end],
            }
        )
        offset = found + max(1, len(query))
    return matches, truncated


def _render_body_observation(
    payload: dict[str, object],
    text: str,
    *,
    offset: int,
    chars: int,
    query: str | None,
    match_limit: int,
    match_context_chars: int,
    include_chunk: bool,
) -> None:
    payload["body_total_chars"] = len(text)
    payload["body_sha256"] = hashlib.sha256(
        text.encode("utf-8", errors="surrogateescape")
    ).hexdigest()
    if include_chunk:
        chunk, _total, next_offset = _body_chunk(text, offset=offset, chars=chars)
        payload["body_offset"] = offset
        payload["body_chars"] = len(chunk)
        payload["next_body_offset"] = next_offset
        if chunk:
            if offset == 0:
                payload["body_head"] = chunk
            payload["body_chunk"] = chunk
    if query is not None:
        matches, truncated = _body_matches(
            text,
            query,
            limit=match_limit,
            context_chars=match_context_chars,
        )
        payload["body_query"] = query
        payload["body_matches"] = matches
        payload["body_matches_truncated"] = truncated


def _response_cache(context: Any) -> dict[str, object] | None:
    cache = getattr(context, "live_response_cache", None)
    if isinstance(cache, dict):
        return cache
    try:
        setattr(context, "live_response_cache", {})
    except (AttributeError, TypeError):
        return None
    cache = getattr(context, "live_response_cache", None)
    return cache if isinstance(cache, dict) else None


def _cache_response(
    context: Any,
    payload: dict[str, object],
    body: str,
) -> str | None:
    if len(body) > _LIVE_RESPONSE_CACHE_MAX_CHARS:
        return None
    cache = _response_cache(context)
    if cache is None:
        return None
    handle = None
    for _attempt in range(_LIVE_RESPONSE_HANDLE_ATTEMPTS):
        candidate = "live:" + secrets.token_hex(12)
        if candidate not in cache:
            handle = candidate
            break
    if handle is None:
        return None
    while len(cache) >= _LIVE_RESPONSE_CACHE_MAX_ITEMS:
        cache.pop(next(iter(cache)))
    payload["response_handle"] = handle
    cache[handle] = _CachedLiveResponse(dict(payload), body)
    return handle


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
    """Fetch or continue one bounded in-memory live response observation."""
    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}
    body_arguments = _body_arguments(arguments)
    if isinstance(body_arguments, dict):
        return body_arguments
    body_offset, body_chars, body_query, match_limit, match_context_chars = (
        body_arguments
    )
    url = str(arguments.get("url") or "").strip()
    requested_handle = str(arguments.get("response_handle") or "").strip()
    if requested_handle:
        if url:
            return {"status": "error", "error": "ambiguous_live_response"}
        cache = _response_cache(context)
        cached = None if cache is None else cache.get(requested_handle)
        if not isinstance(cached, _CachedLiveResponse):
            return {"status": "error", "error": "unknown_response_handle"}
        payload = dict(cached.payload)
        _render_body_observation(
            payload,
            cached.body,
            offset=body_offset,
            chars=body_chars,
            query=body_query,
            match_limit=match_limit,
            match_context_chars=match_context_chars,
            include_chunk=(
                body_query is None
                or "body_offset" in arguments
                or "body_chars" in arguments
            ),
        )
        return payload
    if not url:
        return {"status": "error", "error": "url_or_response_handle_required"}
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
    route, route_error = _resolve_fetch_route(context, route_id)
    if route_error is not None:
        return route_error
    assert route is not None

    try:
        rate_limit_decision = apex_throttle().reserve(
            canonical_apex_hostname(url),
            cost=request_cost_for_url(url),
            execution_scope=getattr(context, "execution_scope", None),
        )
    except RateLimitUnavailable:
        return {
            "status": "error",
            "error": "global_rate_limit_unavailable",
        }
    if not rate_limit_decision.allowed:
        return {
            "status": "error",
            "error": "rate_limited",
            "retry_after_seconds": rate_limit_decision.retry_after_seconds,
            "cost": rate_limit_decision.cost,
        }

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
        # routing and checked again before returning the observation. This does
        # not pin the transport's DNS answer; the network layer must enforce
        # egress policy.
        # Never echo a target or resolved route: either may contain credentials.
        return _network_target_error(exc)
    except Exception as exc:
        capture_result = None
        # Exception messages may contain the resolved proxy URL. Keep route
        # output credential-safe while preserving the actionable error kind.
        fetch_error = type(exc).__name__[:100]
    else:
        fetch_error = None
    finished_at = datetime.now(UTC)

    content_type: str | None = None
    http_status: int | None = None
    final_url = url
    if capture_result is not None:
        raw_content_type = capture_result.content_type
        content_type = str(raw_content_type) if raw_content_type else None
        raw_status = capture_result.status_code
        if isinstance(raw_status, int) and not isinstance(raw_status, bool):
            http_status = raw_status
        final_url = str(capture_result.final_url or url)

    succeeded = (
        capture_result is not None
        and http_status is not None
        and 200 <= http_status < 300
    )

    if route.proxy_endpoint_id is not None:
        try:
            route_response_ok = _route_response_ok(capture_result, http_status)
            reporter = (
                route.pool.report_success
                if route_response_ok
                else route.pool.report_failure
            )
            reporter(route.proxy_endpoint_id, now=finished_at)
            route.session_store.save(route.session_state)
            context.db.commit()
        except Exception:
            context.db.rollback()
            raise

    payload: dict[str, object] = {
        "status": "ok" if succeeded else "fetch_failed",
        "transport": transport,
        "route_id": route.route_id,
        "http_status": http_status,
        "content_type": (content_type or "")[:100] or None,
        "final_url": (final_url or "")[:_URL_CHARS] or None,
        "fetched_at": finished_at.isoformat(),
        "body_bytes": 0,
    }
    if capture_result is not None:
        title = _title_of(capture_result.html)
        if title:
            payload["title"] = title
        raw_body = capture_result.raw_bytes
        text_body = capture_result.html or capture_result.text_content or ""
        payload["body_bytes"] = (
            len(raw_body)
            if raw_body is not None
            else len(text_body.encode("utf-8", errors="surrogateescape"))
        )
        decoded_body = _decoded_body_text(capture_result)
        _cache_response(context, payload, decoded_body)
        _render_body_observation(
            payload,
            decoded_body,
            offset=body_offset,
            chars=body_chars,
            query=body_query,
            match_limit=match_limit,
            match_context_chars=match_context_chars,
            include_chunk=True,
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
    "DIRECT_FETCH_ROUTE_ID",
    "LIVE_EXPLORE_ENV",
    "fetch_live_url",
    "list_fetch_routes",
    "live_explore_enabled",
]
