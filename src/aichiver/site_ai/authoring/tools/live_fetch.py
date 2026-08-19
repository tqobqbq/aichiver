"""Memory-only transport orchestration for authoring live exploration.

Responses become bounded in-memory observations and are never written to URL,
artifact, or capture tables. Every transport still consumes the mandatory
PostgreSQL global per-apex policy. Cross-apex requests require an exact URL
seeded by the host or observed in a successful response in this capability.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from aichiver.capture.base import is_html_content_type
from aichiver.capture.network_policy import (
    NetworkTargetBlocked,
    require_http_url_syntax,
)
from aichiver.capture.politeness.factory import apex_throttle
from aichiver.capture.politeness.postgres import (
    RateLimitUnavailable,
    canonical_apex_hostname,
)
from aichiver.capture.request_cost import request_cost_for_url
import aichiver.site_ai.authoring.tools.live_response as live_response
import aichiver.site_ai.authoring.tools.live_routes as live_routes
from aichiver.site_ai.authoring.tools.live_exploration import live_explore_enabled
from aichiver.site_ai.authoring.tools.live_fetch_contract import (
    validate_live_fetch_request_headers,
)
from aichiver.site_ai.authoring.tools.live_fetch_provenance import LiveFetchProvenance
from aichiver.url_identity import canonical_wire_url


_URL_CHARS = 500
_VALID_TRANSPORTS = frozenset({"http", "browser"})


def fetch_live_url(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Fetch or continue one bounded in-memory live response observation."""

    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}
    body_request = live_response.parse_body_request(arguments)
    if isinstance(body_request, dict):
        return body_request

    raw_url = arguments.get("url")
    url = raw_url if type(raw_url) is str else ""
    requested_handle = str(arguments.get("response_handle") or "").strip()
    if requested_handle:
        if url:
            return {"status": "error", "error": "ambiguous_live_response"}
        if "request_headers" in arguments:
            return {"status": "error", "error": "request_headers_url_only"}
        return live_response.continue_response(
            context,
            requested_handle,
            body_request,
            include_chunk=(
                not body_request.queries
                or "body_offset" in arguments
                or "body_chars" in arguments
            ),
        )
    if not url:
        return {"status": "error", "error": "url_or_response_handle_required"}

    request_headers, request_header_error = validate_live_fetch_request_headers(
        arguments.get("request_headers")
    )
    if request_header_error is not None:
        return request_header_error
    transport = str(arguments.get("transport") or "http").strip().lower()
    try:
        url = canonical_wire_url(url)
    except ValueError:
        return {"status": "error", "error": "invalid_url"}

    provenance = getattr(context, "live_fetch_provenance", None)
    if not isinstance(provenance, LiveFetchProvenance):
        return {
            "status": "error",
            "error": "live_fetch_provenance_unavailable",
        }
    if not provenance.admits(url):
        return {
            "status": "error",
            "error": "cross_apex_provenance_required",
        }
    try:
        require_http_url_syntax(url)
    except NetworkTargetBlocked as exc:
        return _network_target_error(exc)
    if transport not in _VALID_TRANSPORTS:
        return {
            "status": "error",
            "error": "invalid_transport",
            "transport": transport[:40],
        }

    route_id = str(arguments.get("route_id") or "").strip()
    if not route_id:
        route_id = live_routes.default_fetch_route_id(context)
    route, route_error = live_routes.resolve_fetch_route(context, route_id)
    if route_error is not None:
        return live_routes.route_error_with_recovery(
            context,
            route_id,
            route_error,
        )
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
            # Chromium cannot yet consume the numeric-target transport used by
            # HTTP exploration, so browser authoring fails closed.
            raise NetworkTargetBlocked("connection_pin_unavailable")
        capture_result = _fetch_http(
            url,
            route=route,
            request_headers=request_headers,
        )
        require_http_url_syntax(capture_result.final_url or url)
    except NetworkTargetBlocked as exc:
        return _network_target_error(exc)
    except Exception as exc:
        capture_result = None
        # Exception messages can contain a resolved proxy URL. Preserve only
        # the actionable error kind at the model boundary.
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
    live_routes.settle_fetch_route(
        context,
        route,
        capture_result,
        http_status,
        finished_at=finished_at,
    )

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
        live_response.observe_response(
            context,
            payload,
            capture_result,
            body_request,
        )
    if fetch_error:
        payload["error"] = fetch_error
    if succeeded and capture_result is not None:
        _publish_successful_provenance(
            provenance,
            capture_result,
            final_url=final_url,
            transport=transport,
            request_headers_present=bool(request_headers),
        )
    return payload


def _fetch_http(
    url: str,
    *,
    route: live_routes.ResolvedFetchRoute,
    request_headers: dict[str, str] | None,
) -> Any:
    from aichiver.capture.requests_capture import fetch_url

    fetch_kwargs: dict[str, object] = {
        "proxy": route.proxy_url,
        "url_validator": require_http_url_syntax,
    }
    if request_headers:
        fetch_kwargs["headers"] = request_headers
        fetch_kwargs["initial_headers_only"] = True
    if route.proxy_endpoint_id is None:
        fetch_kwargs.update(
            trust_env=False,
            ignore_capture_proxy=True,
            pin_direct_connections=True,
        )
    else:
        fetch_kwargs.update(
            trust_env=False,
            pin_proxy_target_connections=True,
        )
    return fetch_url(url, **fetch_kwargs)


def _publish_successful_provenance(
    provenance: LiveFetchProvenance,
    capture_result: Any,
    *,
    final_url: str,
    transport: str,
    request_headers_present: bool,
) -> None:
    """Publish only bounded facts produced by one successful host fetch."""

    if request_headers_present:
        return

    observed: list[str] = [final_url]
    metadata = getattr(capture_result, "metadata", None)
    if isinstance(metadata, dict):
        redirects = metadata.get("redirect_urls")
        if isinstance(redirects, list):
            observed.extend(value for value in redirects if type(value) is str)
        if transport == "browser":
            resources = metadata.get("resource_urls")
            if isinstance(resources, list):
                observed.extend(value for value in resources if type(value) is str)

    html = getattr(capture_result, "html", None)
    if isinstance(html, str) and is_html_content_type(
        getattr(capture_result, "content_type", None)
    ):
        from aichiver.site_ai.authoring.tools.discovery import discover_urls

        try:
            observed.extend(discover_urls(html, final_url))
        except (TypeError, ValueError):
            pass
    provenance.publish(observed)


def _network_target_error(exc: NetworkTargetBlocked) -> dict[str, object]:
    reason = str(exc)
    if reason == "invalid_url":
        return {"status": "error", "error": "invalid_url"}
    if reason not in {
        "dns_resolution_failed",
        "non_public_target",
        "connection_pin_unavailable",
        "proxy_secondary_resolution_unavailable",
    }:
        reason = "non_public_target"
    return {
        "status": "error",
        "error": "network_target_blocked",
        "reason": reason,
    }


__all__ = ["fetch_live_url"]
