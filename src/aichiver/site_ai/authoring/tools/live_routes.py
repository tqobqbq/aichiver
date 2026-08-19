"""Anonymous route catalog and resolution for authoring live fetches."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func

from aichiver.db.enums import ProxyHealth
from aichiver.site_ai.authoring.tools.live_exploration import live_explore_enabled


DIRECT_FETCH_ROUTE_ID = "direct"
AUTO_POOL_FETCH_ROUTE_ID = "pool:auto"
_OPAQUE_ROUTE_TOKEN_CHARS = 20
_ROUTE_TOKEN_KEY = secrets.token_bytes(32)
_ROUTE_BLOCK_STATUSES = frozenset({403, 407, 429})
_FETCH_ROUTE_RECOVERY = (
    "Do not retry the failed route_id. If the same URL is still necessary, make "
    "at most one new fetch_live_url call with retry_route_id; otherwise continue "
    "without this evidence. The host has not retried the network request."
)


@dataclass(slots=True)
class ResolvedFetchRoute:
    route_id: str
    proxy_url: str | None = None
    proxy_endpoint_id: int | None = None
    pool: Any | None = None
    session_store: Any | None = None
    session_state: Any | None = None


def list_fetch_routes(
    context: Any,
    _arguments: dict[str, object] | None = None,
) -> dict[str, object]:
    """List usable routes without revealing proxy endpoint material."""

    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}

    from aichiver.settings import authoring_settings

    settings = authoring_settings()
    now = datetime.now(UTC)
    rows = _proxy_rows(context)
    observations = _successful_route_observations(context)
    endpoint_routes: list[dict[str, object]] = []
    available_count = 0
    for row in rows:
        available, availability = endpoint_availability(
            row,
            pool_enabled=settings.proxy_pool_enabled,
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

    auto_available = settings.proxy_pool_enabled and available_count > 0
    direct_successes = int(observations.get(None, 0))
    pool_successes = sum(
        count for endpoint_id, count in observations.items() if endpoint_id is not None
    )
    default_route_id = (
        AUTO_POOL_FETCH_ROUTE_ID if auto_available else DIRECT_FETCH_ROUTE_ID
    )
    recommended_route_id = (
        DIRECT_FETCH_ROUTE_ID
        if direct_successes > pool_successes
        else AUTO_POOL_FETCH_ROUTE_ID if auto_available else DIRECT_FETCH_ROUTE_ID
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
            else (
                "ready"
                if auto_available
                else (
                    "pool_disabled"
                    if not settings.proxy_pool_enabled
                    else "no_available_endpoints"
                )
            )
        ),
        "available_endpoint_count": available_count,
        "endpoint_count": len(rows),
        "observed_apex_success_count": pool_successes,
    }
    primary = (
        auto_route if recommended_route_id == AUTO_POOL_FETCH_ROUTE_ID else direct_route
    )
    secondary = direct_route if primary is auto_route else auto_route
    return {
        "status": "ok",
        "default_route_id": default_route_id,
        "recommended_route_id": recommended_route_id,
        "probe_guidance": (
            "Representative success can justify reusing a route for similar requests. "
            "Do not reuse a stale or unavailable route. On connect, timeout, TLS, or "
            "proxy-sensitive blocking failure, try another currently available route at "
            "most once. An ordinary HTTP non-2xx response is evidence, not by itself a "
            "route failure."
        ),
        "routes": [primary, secondary, *endpoint_routes],
    }


def resolve_fetch_route(
    context: Any,
    route_id: str,
) -> tuple[ResolvedFetchRoute | None, dict[str, object] | None]:
    normalized = route_id.strip() or DIRECT_FETCH_ROUTE_ID
    if normalized == DIRECT_FETCH_ROUTE_ID:
        return ResolvedFetchRoute(route_id=DIRECT_FETCH_ROUTE_ID), None

    from aichiver.capture.escalation.proxy_pool import ProxyPool
    from aichiver.capture.escalation.session import ApexSessionStore
    from aichiver.settings import authoring_settings

    settings = authoring_settings()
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
        available, reason = endpoint_availability(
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
        ResolvedFetchRoute(
            route_id=resolved_id,
            proxy_url=candidate.proxy_url,
            proxy_endpoint_id=int(candidate.id),
            pool=pool,
            session_store=store,
            session_state=state,
        ),
        None,
    )


def default_fetch_route_id(context: Any) -> str:
    catalog = list_fetch_routes(context)
    if catalog.get("status") != "ok":
        return DIRECT_FETCH_ROUTE_ID
    route_id = str(catalog.get("default_route_id") or "").strip()
    if route_id not in {DIRECT_FETCH_ROUTE_ID, AUTO_POOL_FETCH_ROUTE_ID}:
        return DIRECT_FETCH_ROUTE_ID
    return route_id


def route_error_with_recovery(
    context: Any,
    failed_route_id: str,
    route_error: dict[str, object],
) -> dict[str, object]:
    if route_error.get("error") not in {
        "unknown_fetch_route",
        "fetch_route_unavailable",
    }:
        return route_error
    payload = dict(route_error)
    retry_route_id = _retry_fetch_route_id(context, failed_route_id)
    if retry_route_id is not None:
        payload["retry_route_id"] = retry_route_id
        payload["recovery"] = _FETCH_ROUTE_RECOVERY
    return payload


def settle_fetch_route(
    context: Any,
    route: ResolvedFetchRoute,
    capture_result: object,
    http_status: object,
    *,
    finished_at: datetime,
) -> None:
    """Record one proxy-route outcome and persist its sticky session state."""

    if route.proxy_endpoint_id is None:
        return
    try:
        reporter = (
            route.pool.report_success
            if _route_response_ok(capture_result, http_status)
            else route.pool.report_failure
        )
        reporter(route.proxy_endpoint_id, now=finished_at)
        route.session_store.save(route.session_state)
        context.db.commit()
    except Exception:
        context.db.rollback()
        raise


def endpoint_availability(
    row: Any,
    *,
    pool_enabled: bool,
    now: datetime,
) -> tuple[bool, str]:
    if not pool_enabled:
        return False, "pool_disabled"
    if not bool(row.enabled):
        return False, "disabled"
    if row.health == ProxyHealth.DEAD:
        return False, "dead"
    cooldown_until = _as_utc(row.cooldown_until)
    if cooldown_until is not None and cooldown_until > now:
        return False, "cooldown"
    return True, "ready"


def _retry_fetch_route_id(context: Any, failed_route_id: str) -> str | None:
    try:
        catalog = list_fetch_routes(context)
    except Exception:
        return None
    if catalog.get("status") != "ok":
        return None
    routes = catalog.get("routes")
    if not isinstance(routes, list):
        return None
    available_ids: list[str] = []
    for route in routes:
        if not isinstance(route, dict) or route.get("available") is not True:
            continue
        route_id = str(route.get("route_id") or "").strip()
        if _safe_route_id_for_output(route_id) == route_id:
            available_ids.append(route_id)
    failed_safe_id = _safe_route_id_for_output(failed_route_id.strip())
    preferred = (
        str(catalog.get("recommended_route_id") or "").strip(),
        str(catalog.get("default_route_id") or "").strip(),
        DIRECT_FETCH_ROUTE_ID,
        *available_ids,
    )
    for route_id in preferred:
        if route_id != failed_safe_id and route_id in available_ids:
            return route_id
    return None


def _proxy_rows(context: Any) -> list[Any]:
    from aichiver.db.models import ProxyEndpoint

    return context.db.query(ProxyEndpoint).order_by(ProxyEndpoint.id.asc()).all()


def _successful_route_observations(context: Any) -> dict[int | None, int]:
    from aichiver.db.models import FullDomain, GetCapture, GetUrl

    rows = (
        context.db.query(GetCapture.proxy_endpoint_id, func.count(GetCapture.id))
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == int(context.apex_domain_id),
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


def _opaque_route_id(proxy_endpoint_id: int, proxy_url: str) -> str:
    material = f"aichiver-site-ai-route-v1\0{proxy_endpoint_id}\0{proxy_url}".encode(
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


def _route_response_ok(capture_result: object, http_status: object) -> bool:
    return (
        capture_result is not None
        and isinstance(http_status, int)
        and not isinstance(http_status, bool)
        and http_status not in _ROUTE_BLOCK_STATUSES
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


__all__ = [
    "AUTO_POOL_FETCH_ROUTE_ID",
    "DIRECT_FETCH_ROUTE_ID",
    "ResolvedFetchRoute",
    "default_fetch_route_id",
    "endpoint_availability",
    "list_fetch_routes",
    "resolve_fetch_route",
    "route_error_with_recovery",
    "settle_fetch_route",
]
