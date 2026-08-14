from __future__ import annotations

from collections.abc import Callable
from email.message import Message
from urllib.parse import urlsplit

from webarchiver.capture.base import CaptureResult, is_html_content_type
from webarchiver.capture.network_policy import (
    NetworkRouteAction,
    NetworkRouteDecision,
    NetworkTargetBlocked,
    decide_network_route,
)
from webarchiver.capture.playwright_navigation import navigate_once
from webarchiver.capture.proxy_context import (
    current_capture_proxy,
    current_capture_storage_state,
    current_capture_user_agent,
)
from webarchiver.capture.requests_capture import fetch_url
from webarchiver.http_content_type import normalize_content_type_header
from webarchiver.request_identity import validate_multipart_boundary
from webarchiver.settings import get_settings
from webarchiver.url_identity import canonical_wire_url


_LOCAL_NON_NETWORK_SCHEMES = frozenset({"about", "blob", "data"})
_CDP_REQUEST_STAGE = "Request"
_CDP_BLOCK_ERROR_REASON = "BlockedByClient"


def capture_with_playwright(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    storage_state: dict | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    fallback_to_requests: bool = True,
    ignore_capture_proxy: bool = False,
    url_validator: Callable[[str], None] | None = None,
) -> CaptureResult:
    """Render ``url`` in headless Chromium.

    ``storage_state`` (Playwright's ``{"cookies": [...], "origins": [...]}``
    shape) seeds the browser context so a per-apex session — cookies *and*
    localStorage — carries over; the post-navigation state is returned in
    ``metadata["storage_state"]``. ``user_agent`` pins the UA so cookies stay
    valid across the requests/browser tiers.
    """

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        if not fallback_to_requests:
            raise RuntimeError("Playwright is unavailable") from exc
        fetch_kwargs: dict[str, object] = {
            "proxy": proxy,
            "user_agent": user_agent,
        }
        if headers:
            fetch_kwargs["headers"] = headers
            fetch_kwargs["initial_headers_only"] = True
        if ignore_capture_proxy:
            fetch_kwargs.update(trust_env=False, ignore_capture_proxy=True)
        if url_validator is not None or headers:
            fetch_kwargs["url_validator"] = url_validator
        result = fetch_url(url, **fetch_kwargs)
        result.metadata.update(
            {
                "requested_transport": "playwright",
                "transport_fallback_reason": "playwright_unavailable",
                "transport_fallback_error_kind": type(exc).__name__,
            }
        )
        return result

    settings = get_settings()
    if storage_state is None:
        storage_state = current_capture_storage_state()
    if user_agent is None:
        user_agent = current_capture_user_agent()
    resource_urls: list[str] = []
    validated_response_urls: set[str] = set()
    network_requests: list[dict[str, str]] = []
    route_discovered_urls: list[str] = []
    blocked_network_target = False
    authored_header_redirect_blocked = False
    authored_initial_request_id: str | None = None
    with sync_playwright() as playwright:
        launch_kwargs: dict[str, object] = {
            "headless": True,
            "args": ["--disable-dev-shm-usage"],
        }
        proxy_url = None if ignore_capture_proxy else proxy or current_capture_proxy()
        if proxy_url:
            launch_kwargs["proxy"] = {"server": proxy_url}
        browser = playwright.chromium.launch(**launch_kwargs)
        context_kwargs: dict[str, object] = {
            "storage_state": storage_state,
            "user_agent": user_agent,
        }
        if url_validator is not None or headers:
            # Playwright routing cannot intercept requests already claimed by
            # a service worker. Disable them for a guarded exploration so all
            # HTTP(S) navigation and subresource requests cross our route.
            context_kwargs["service_workers"] = "block"
        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        canonical_initial_url = canonical_wire_url(url)
        authored_header_names = {
            str(name).casefold() for name in (headers or {})
        }

        # Playwright's high-level route handler runs only for the first URL of
        # a redirect chain, and a ``continue_(headers=...)`` override applies
        # to every hop in that chain.  Site-AI needs the opposite contract:
        # validate each HTTP(S) hop immediately before transport and attach
        # authored headers to the exact initial document request only. CDP's
        # Fetch.requestPaused event covers redirect-created requests. Chromium
        # can nevertheless retain browser-owned headers such as Referer in the
        # redirected request, so an authored-header redirect is failed closed
        # before its next hop reaches the network.
        cdp = None
        if url_validator is not None or headers:
            new_cdp_session = getattr(context, "new_cdp_session", None)
            if not callable(new_cdp_session):
                browser.close()
                raise RuntimeError("Playwright request-hop interception is unavailable")
            try:
                cdp = new_cdp_session(page)
            except Exception as exc:
                browser.close()
                raise RuntimeError(
                    "Playwright request-hop interception is unavailable"
                ) from exc

            def pause_network_request(event: object) -> None:
                nonlocal authored_header_redirect_blocked
                nonlocal authored_initial_request_id
                nonlocal blocked_network_target
                if not isinstance(event, dict):
                    blocked_network_target = True
                    return
                request_id = event.get("requestId")
                request_data = event.get("request")
                if not isinstance(request_id, str) or not isinstance(
                    request_data, dict
                ):
                    blocked_network_target = True
                    if isinstance(request_id, str):
                        cdp.send(
                            "Fetch.failRequest",
                            {
                                "requestId": request_id,
                                "errorReason": _CDP_BLOCK_ERROR_REASON,
                            },
                        )
                    return
                request_url = request_data.get("url")
                if not isinstance(request_url, str):
                    blocked_network_target = True
                    cdp.send(
                        "Fetch.failRequest",
                        {
                            "requestId": request_id,
                            "errorReason": _CDP_BLOCK_ERROR_REASON,
                        },
                    )
                    return
                redirected_request_id = event.get("redirectedRequestId")
                if (
                    authored_header_names
                    and isinstance(redirected_request_id, str)
                    and redirected_request_id == authored_initial_request_id
                ):
                    # Chromium retains an authored Referer (and may retain
                    # other overrides) in the redirect request before this
                    # pause. CDP cannot reliably delete such browser-owned
                    # headers. Abort before transport instead of claiming the
                    # header was stripped.
                    authored_header_redirect_blocked = True
                    cdp.send(
                        "Fetch.failRequest",
                        {
                            "requestId": request_id,
                            "errorReason": _CDP_BLOCK_ERROR_REASON,
                        },
                    )
                    return
                scheme = urlsplit(request_url).scheme.casefold()
                if scheme in _LOCAL_NON_NETWORK_SCHEMES:
                    cdp.send("Fetch.continueRequest", {"requestId": request_id})
                    return
                if scheme not in {"http", "https"}:
                    blocked_network_target = True
                    cdp.send(
                        "Fetch.failRequest",
                        {
                            "requestId": request_id,
                            "errorReason": _CDP_BLOCK_ERROR_REASON,
                        },
                    )
                    return
                validation_blocked = False
                try:
                    canonical_request_url = canonical_wire_url(request_url)
                    if url_validator is not None:
                        url_validator(canonical_request_url)
                except Exception:
                    validation_blocked = True
                    blocked_network_target = True
                method = str(request_data.get("method") or "GET")
                resource_type = str(event.get("resourceType") or "other")
                decision = (
                    NetworkRouteDecision(
                        NetworkRouteAction.BLOCK,
                        "network_boundary",
                    )
                    if validation_blocked
                    else decide_network_route(
                        request_url,
                        resource_type=resource_type,
                        method=method,
                    )
                )
                network_requests.append(
                    {
                        "url": request_url,
                        "method": method,
                        "resource_type": resource_type.casefold(),
                        "action": decision.action.value,
                        "reason": decision.reason,
                    }
                )
                if decision.action == NetworkRouteAction.BLOCK:
                    blocked_network_target = True
                    cdp.send(
                        "Fetch.failRequest",
                        {
                            "requestId": request_id,
                            "errorReason": _CDP_BLOCK_ERROR_REASON,
                        },
                    )
                    return
                if (
                    decision.action == NetworkRouteAction.ROUTE_AS_CRAWL
                    and request_url not in route_discovered_urls
                ):
                    route_discovered_urls.append(request_url)

                validated_response_urls.add(canonical_request_url)
                is_initial_navigation = (
                    resource_type.casefold() == "document"
                    and canonical_request_url == canonical_initial_url
                    and event.get("redirectedRequestId") is None
                )
                parameters: dict[str, object] = {"requestId": request_id}
                raw_request_headers = request_data.get("headers")
                request_headers = {
                    str(name): str(value)
                    for name, value in (
                        raw_request_headers.items()
                        if isinstance(raw_request_headers, dict)
                        else ()
                    )
                }
                if is_initial_navigation:
                    authored_initial_request_id = request_id
                    merged_headers = dict(request_headers)
                    merged_headers.update(headers or {})
                    parameters["headers"] = [
                        {"name": name, "value": value}
                        for name, value in merged_headers.items()
                    ]
                cdp.send("Fetch.continueRequest", parameters)

            try:
                cdp.on("Fetch.requestPaused", pause_network_request)
                cdp.send(
                    "Fetch.enable",
                    {
                        "patterns": [
                            {
                                "urlPattern": "*",
                                "requestStage": _CDP_REQUEST_STAGE,
                            },
                        ]
                    },
                )
            except Exception as exc:
                browser.close()
                raise RuntimeError(
                    "Playwright request-hop interception is unavailable"
                ) from exc

        def route_network_request(route, request) -> None:
            nonlocal blocked_network_target
            request_url = request.url
            scheme = urlsplit(request_url).scheme.casefold()
            if scheme in _LOCAL_NON_NETWORK_SCHEMES:
                route.continue_()
                return
            if scheme not in {"http", "https"}:
                blocked_network_target = True
                route.abort()
                return
            validation_blocked = False
            if url_validator is not None:
                try:
                    url_validator(request_url)
                except Exception:
                    validation_blocked = True
                    blocked_network_target = True
            decision = (
                NetworkRouteDecision(NetworkRouteAction.BLOCK, "network_boundary")
                if validation_blocked
                else decide_network_route(
                    request_url,
                    resource_type=getattr(request, "resource_type", "other") or "other",
                    method=getattr(request, "method", "GET") or "GET",
                )
            )
            network_requests.append(
                {
                    "url": request_url,
                    "method": getattr(request, "method", "GET") or "GET",
                    "resource_type": getattr(request, "resource_type", "other") or "other",
                    "action": decision.action.value,
                    "reason": decision.reason,
                }
            )
            if decision.action == NetworkRouteAction.BLOCK:
                route.abort()
                return
            if decision.action == NetworkRouteAction.ROUTE_AS_CRAWL and request_url not in route_discovered_urls:
                route_discovered_urls.append(request_url)
            route.continue_()

        def block_web_socket(web_socket_route) -> None:
            nonlocal blocked_network_target
            blocked_network_target = True
            web_socket_route.close(code=1008, reason="network boundary")

        if cdp is None:
            page.route("**/*", route_network_request)
        route_web_socket = getattr(page, "route_web_socket", None)
        if callable(route_web_socket):
            route_web_socket("**/*", block_web_socket)
        else:
            browser.close()
            raise RuntimeError("Playwright WebSocket routing is unavailable")
        def record_successful_response(response) -> None:
            try:
                status = response.status
                response_url = response.url
            except Exception:
                return
            if (
                isinstance(status, int)
                and not isinstance(status, bool)
                and 200 <= status < 300
                and isinstance(response_url, str)
            ):
                try:
                    canonical_response_url = canonical_wire_url(response_url)
                except ValueError:
                    return
                if (
                    (url_validator is None and not headers)
                    or canonical_response_url in validated_response_urls
                ) and canonical_response_url not in resource_urls:
                    resource_urls.append(canonical_response_url)

        page.on("response", record_successful_response)

        timeout_ms = int(settings.default_playwright_timeout_seconds * 1000)
        try:
            response = navigate_once(page, url, timeout_ms=timeout_ms)
        except Exception as exc:
            if authored_header_redirect_blocked:
                browser.close()
                raise RuntimeError(
                    "Playwright initial-header redirect is unsupported"
                ) from exc
            if blocked_network_target:
                browser.close()
                raise NetworkTargetBlocked("non_public_target") from exc
            raise
        if authored_header_redirect_blocked:
            browser.close()
            raise RuntimeError("Playwright initial-header redirect is unsupported")
        if blocked_network_target:
            browser.close()
            raise NetworkTargetBlocked("non_public_target")
        rendered = page.content()
        final_url = page.url
        headers: dict[str, str] = {}
        content_type = None
        status_code = None
        response_body: bytes | None = None
        if response is not None:
            try:
                headers = dict(response.headers)
            except Exception:
                headers = {}
            content_type = headers.get("content-type")
            try:
                status_code = response.status
            except Exception:
                status_code = None
        # Header-less responses count as HTML: `rendered` is all we have.  A
        # real wire boundary takes precedence over an HTML-ish media type:
        # page.content() exposes Chromium's interpretation of the entity and
        # cannot preserve the delimiter-framed response bytes.
        has_wire_boundary = _has_valid_wire_boundary(content_type)
        is_html = (
            content_type is None or is_html_content_type(content_type)
        ) and not has_wire_boundary
        if response is not None and not is_html:
            # Byte-oriented or boundary-framed response: archive the network
            # response, not Chromium's DOM wrapper.
            try:
                response_body = response.body()
            except Exception as exc:
                if has_wire_boundary:
                    browser.close()
                    raise RuntimeError(
                        "boundary-framed Playwright response body is unavailable"
                    ) from exc
                response_body = None
        captured_state = _safe_storage_state(context)
        redirect_urls = _playwright_redirect_urls(response)
        browser.close()
    returned_content_type = (
        _rendered_html_content_type(content_type)
        if is_html and response_body is None
        else content_type
    )
    return CaptureResult(
        request_url=url,
        final_url=final_url,
        status_code=status_code,
        content_type=returned_content_type,
        html=rendered if is_html else None,
        raw_bytes=response_body if response_body is not None else rendered.encode("utf-8"),
        text_content=rendered if is_html else None,
        metadata={
            "headers": headers,
            "transport": "playwright",
            "resource_urls": resource_urls,
            "redirect_urls": redirect_urls,
            "network_requests": network_requests,
            "route_discovered_urls": route_discovered_urls,
            "storage_state": captured_state,
        },
    )


def _rendered_html_content_type(response_content_type: str | None) -> str:
    """Describe the UTF-8 DOM bytes returned by ``page.content()`` accurately."""

    media_type = str(response_content_type or "text/html").split(";", 1)[0].strip().lower()
    return f"{media_type or 'text/html'}; charset=utf-8"


def _playwright_redirect_urls(response: object) -> list[str]:
    """Return canonical main-navigation request URLs after the first hop."""

    try:
        request = response.request
    except Exception:
        return []
    reversed_chain: list[str] = []
    while request is not None and len(reversed_chain) < 21:
        try:
            reversed_chain.append(canonical_wire_url(str(request.url)))
            request = request.redirected_from
        except (AttributeError, TypeError, ValueError):
            return []
    chain = list(reversed(reversed_chain))
    return list(dict.fromkeys(chain[1:]))


def _has_valid_wire_boundary(content_type: str | None) -> bool:
    """Return whether a wire Content-Type has one usable boundary value."""

    try:
        normalized = normalize_content_type_header(content_type)
    except ValueError:
        return False
    if normalized is None:
        return False

    message = Message()
    message["content-type"] = normalized
    boundary_parameters = [
        name
        for name, _value in message.get_params(
            header="content-type",
            unquote=False,
        )[1:]
        if str(name).strip().casefold() == "boundary"
    ]
    if len(boundary_parameters) != 1:
        return False
    boundary = message.get_param(
        "boundary",
        header="content-type",
        unquote=True,
    )
    try:
        validate_multipart_boundary(boundary)
    except ValueError:
        return False
    return True


def _safe_storage_state(context) -> dict:
    try:
        return context.storage_state()
    except Exception:
        return {"cookies": [], "origins": []}
