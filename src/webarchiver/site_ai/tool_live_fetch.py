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
PostgreSQL global per-apex policy. Cross-apex requests require an exact URL
seeded by the host or observed in a successful response in this capability.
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
from webarchiver.capture.base import is_html_content_type
from webarchiver.capture.network_policy import (
    NetworkTargetBlocked,
    require_public_http_url,
)
from webarchiver.capture.politeness import apex_throttle
from webarchiver.capture.request_cost import request_cost_for_url
from webarchiver.db.enums import ProxyHealth
from webarchiver.site_ai.live_fetch_headers import (
    validate_live_fetch_request_headers,
)
from webarchiver.site_ai.live_fetch_provenance import LiveFetchProvenance
from webarchiver.url_identity import canonical_wire_url

LIVE_EXPLORE_ENV = "WEBARCHIVER_SITE_AI_LIVE_EXPLORE"
DIRECT_FETCH_ROUTE_ID = "direct"
AUTO_POOL_FETCH_ROUTE_ID = "pool:auto"
_BODY_HEAD_CHARS = 1200
_BODY_CHUNK_MAX_CHARS = 8000
_BODY_OFFSET_MAX = 10_000_000
_BODY_QUERY_MAX_CHARS = 200
_BODY_QUERIES_MAX_ITEMS = 8
_BODY_MATCH_LIMIT_MAX = 10
_BODY_MATCH_CONTEXT_MAX_CHARS = 1000
_BODY_MATCH_OUTPUT_MAX_CHARS = 8000
_LIVE_RESPONSE_CACHE_MAX_ITEMS = 8
_LIVE_RESPONSE_CACHE_MAX_CHARS = 1_000_000
_LIVE_RESPONSE_HANDLE_ATTEMPTS = 8
_UNKNOWN_RESPONSE_HANDLE_RECOVERY = (
    "Only the 8 most recently created textual response handles are retained in "
    "this session. Do not guess or retry this handle. If the evidence is still "
    "necessary, fetch its original URL once to obtain a new handle."
)
_FETCH_ROUTE_RECOVERY = (
    "Do not retry the failed route_id. If the same URL is still necessary, make "
    "at most one new fetch_live_url call with retry_route_id; otherwise continue "
    "without this evidence. The host has not retried the network request."
)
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


def _is_textual_content_type(content_type: object) -> bool:
    media_type = str(content_type or "").split(";", 1)[0].strip().casefold()
    return bool(
        media_type.startswith("text/")
        or media_type
        in {
            "application/json",
            "application/javascript",
            "application/x-javascript",
            "application/xhtml+xml",
            "application/xml",
        }
        or media_type.endswith("+json")
        or media_type.endswith("+xml")
    )


def _decode_textual_raw_body(raw_bytes: bytes, content_type: object) -> str | None:
    if not _is_textual_content_type(content_type):
        return None
    charset = "utf-8"
    for parameter in str(content_type or "").split(";")[1:]:
        name, separator, value = parameter.partition("=")
        if separator and name.strip().casefold() == "charset":
            candidate = value.strip().strip("\"'").casefold()
            if (
                not candidate
                or len(candidate) > 64
                or not all(
                    character.isalnum() or character in {"-", "_", "."}
                    for character in candidate
                )
            ):
                return None
            charset = candidate
            break
    try:
        return raw_bytes.decode(charset, "strict")
    except (LookupError, UnicodeDecodeError):
        return None


def _capture_body_observation(
    capture_result: Any,
) -> tuple[bytes | None, str | None, str, str | None]:
    """Bind byte identity and optional text to one captured response."""

    html = capture_result.html
    text_content = capture_result.text_content
    decoded_text = (
        str(html)
        if html is not None
        else str(text_content) if text_content is not None else None
    )
    raw_bytes = capture_result.raw_bytes
    if decoded_text is None and raw_bytes is not None:
        decoded_text = _decode_textual_raw_body(
            raw_bytes,
            capture_result.content_type,
        )
    if raw_bytes is not None:
        return (
            bytes(raw_bytes),
            decoded_text,
            "text" if decoded_text is not None else "bytes_only",
            "capture_raw_bytes",
        )
    if decoded_text is not None:
        return (
            decoded_text.encode("utf-8", errors="surrogateescape"),
            decoded_text,
            "text",
            "text_utf8_fallback",
        )
    return None, None, "unavailable", None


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
) -> tuple[int, int, tuple[str, ...], int, int] | dict[str, object]:
    raw_offset = arguments.get("body_offset", 0)
    raw_chars = arguments.get("body_chars", _BODY_HEAD_CHARS)
    raw_query = arguments.get("body_query")
    raw_queries = arguments.get("body_queries")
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
        return {
            "status": "error",
            "error": "invalid_body_range",
            "limits": {
                "body_offset": {"minimum": 0, "maximum": _BODY_OFFSET_MAX},
                "body_chars": {"minimum": 1, "maximum": _BODY_CHUNK_MAX_CHARS},
            },
        }
    if raw_query is not None and raw_queries is not None:
        return {"status": "error", "error": "ambiguous_body_query"}
    queries: tuple[str, ...]
    if raw_query is not None:
        if (
            not isinstance(raw_query, str)
            or not raw_query
            or len(raw_query) > _BODY_QUERY_MAX_CHARS
        ):
            return {
                "status": "error",
                "error": "invalid_body_query",
                "limits": {"body_query_max_chars": _BODY_QUERY_MAX_CHARS},
            }
        queries = (raw_query,)
    elif raw_queries is not None:
        valid_queries = (
            isinstance(raw_queries, list)
            and 1 <= len(raw_queries) <= _BODY_QUERIES_MAX_ITEMS
            and all(
                isinstance(query, str)
                and bool(query)
                and len(query) <= _BODY_QUERY_MAX_CHARS
                for query in raw_queries
            )
        )
        if not valid_queries or len(set(raw_queries)) != len(raw_queries):
            return {
                "status": "error",
                "error": "invalid_body_queries",
                "limits": {
                    "maximum_items": _BODY_QUERIES_MAX_ITEMS,
                    "item_max_chars": _BODY_QUERY_MAX_CHARS,
                    "unique_items": True,
                },
            }
        queries = tuple(raw_queries)
    else:
        queries = ()
    if (
        isinstance(raw_match_limit, bool)
        or not isinstance(raw_match_limit, int)
        or not 1 <= raw_match_limit <= _BODY_MATCH_LIMIT_MAX
        or isinstance(raw_context, bool)
        or not isinstance(raw_context, int)
        or not 1 <= raw_context <= _BODY_MATCH_CONTEXT_MAX_CHARS
    ):
        return {
            "status": "error",
            "error": "invalid_body_match_range",
            "limits": {
                "body_match_limit": {
                    "minimum": 1,
                    "maximum": _BODY_MATCH_LIMIT_MAX,
                },
                "body_match_context_chars": {
                    "minimum": 1,
                    "maximum": _BODY_MATCH_CONTEXT_MAX_CHARS,
                },
            },
        }
    return (
        int(raw_offset),
        int(raw_chars),
        queries,
        int(raw_match_limit),
        int(raw_context),
    )


def _body_match_offsets(
    text: str,
    query: str,
    *,
    limit: int,
) -> tuple[list[int], bool]:
    matches: list[int] = []
    offset = 0
    truncated = False
    while True:
        found = text.find(query, offset)
        if found < 0:
            break
        if len(matches) >= limit:
            truncated = True
            break
        matches.append(found)
        offset = found + max(1, len(query))
    return matches, truncated


def _merged_body_intervals(
    intervals: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(intervals):
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
            continue
        previous_start, previous_end = merged[-1]
        merged[-1] = (previous_start, max(previous_end, end))
    return merged


def _body_query_observation(
    text: str,
    queries: tuple[str, ...],
    *,
    limit: int,
    context_chars: int,
) -> dict[str, object]:
    """Search one cached body and share bounded context across all literals."""

    offsets_by_query: list[list[int]] = []
    source_truncated: list[bool] = []
    for query in queries:
        offsets, truncated = _body_match_offsets(text, query, limit=limit)
        offsets_by_query.append(offsets)
        source_truncated.append(truncated)

    # Round-robin selection keeps one frequent literal from consuming the
    # shared body-text allowance before another literal returns any evidence.
    candidates: list[tuple[int, int, int, int]] = []
    for match_index in range(limit):
        for query_index, offsets in enumerate(offsets_by_query):
            if match_index >= len(offsets):
                continue
            match_offset = offsets[match_index]
            start = max(0, match_offset - context_chars // 2)
            end = min(
                len(text),
                match_offset + len(queries[query_index]) + context_chars // 2,
            )
            candidates.append((query_index, match_offset, start, end))

    selected: list[tuple[int, int, int, int]] = []
    selected_intervals: list[tuple[int, int]] = []
    output_truncated_by_query = [False] * len(queries)
    for candidate in candidates:
        query_index, _match_offset, start, end = candidate
        proposed = _merged_body_intervals([*selected_intervals, (start, end)])
        if sum(
            interval_end - interval_start for interval_start, interval_end in proposed
        ) <= (_BODY_MATCH_OUTPUT_MAX_CHARS):
            selected.append(candidate)
            selected_intervals = proposed
        else:
            output_truncated_by_query[query_index] = True

    chunks = [
        {
            "chunk_index": index,
            "chunk_offset": start,
            "body_chunk": text[start:end],
        }
        for index, (start, end) in enumerate(selected_intervals)
    ]
    chunk_by_match: dict[tuple[int, int], int] = {}
    for query_index, match_offset, start, end in selected:
        chunk_index = next(
            index
            for index, (chunk_start, chunk_end) in enumerate(selected_intervals)
            if chunk_start <= start and end <= chunk_end
        )
        chunk_by_match[(query_index, match_offset)] = chunk_index

    return {
        "body_query_results": [
            {
                "query": query,
                "matches": [
                    {
                        "match_offset": match_offset,
                        "chunk_index": chunk_by_match.get((index, match_offset)),
                    }
                    for match_offset in offsets_by_query[index]
                ],
                "matches_truncated": source_truncated[index],
                "match_context_truncated": output_truncated_by_query[index],
            }
            for index, query in enumerate(queries)
        ],
        "body_match_chunks": chunks,
        "body_match_output_chars": sum(
            len(str(chunk["body_chunk"])) for chunk in chunks
        ),
        "body_match_output_limit_chars": _BODY_MATCH_OUTPUT_MAX_CHARS,
        "body_match_output_truncated": any(output_truncated_by_query),
    }


def _render_body_observation(
    payload: dict[str, object],
    text: str,
    *,
    offset: int,
    chars: int,
    queries: tuple[str, ...],
    match_limit: int,
    match_context_chars: int,
    include_chunk: bool,
) -> None:
    payload["body_total_chars"] = len(text)
    if include_chunk:
        chunk, _total, next_offset = _body_chunk(text, offset=offset, chars=chars)
        payload["body_offset"] = offset
        payload["body_chars"] = len(chunk)
        payload["next_body_offset"] = next_offset
        if chunk:
            if offset == 0:
                payload["body_head"] = chunk
            payload["body_chunk"] = chunk
    if queries:
        payload.update(
            _body_query_observation(
                text,
                queries,
                limit=match_limit,
                context_chars=match_context_chars,
            )
        )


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


def live_response_samples(
    context: Any,
    handles: object,
    *,
    maximum: int = _LIVE_RESPONSE_CACHE_MAX_ITEMS,
) -> list[dict[str, str]]:
    """Resolve current-session handles for host-side authoring tools.

    Full response bodies never cross the model boundary through this helper.
    Callers receive only the in-process values needed to run another audited
    authoring capability, such as codec induction or validation.
    """

    if not isinstance(handles, list) or not handles:
        raise ValueError("response_handles must be a non-empty list")
    if len(handles) > max(1, int(maximum)):
        raise ValueError("response_handles exceeds the session response limit")
    cache = _response_cache(context)
    if cache is None:
        raise ValueError("live response cache is unavailable")
    samples: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw_handle in handles:
        if not isinstance(raw_handle, str) or not raw_handle.strip():
            raise ValueError("response_handles must contain non-empty strings")
        handle = raw_handle.strip()
        if handle in seen:
            raise ValueError("response_handles must not contain duplicates")
        seen.add(handle)
        cached = cache.get(handle)
        if not isinstance(cached, _CachedLiveResponse):
            raise ValueError("unknown or expired live response handle")
        url = str(cached.payload.get("final_url") or "").strip()
        if not url:
            raise ValueError("live response has no final URL")
        samples.append({"handle": handle, "url": url, "html": cached.body})
    return samples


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


def _endpoint_availability(
    row: Any, *, pool_enabled: bool, now: datetime
) -> tuple[bool, str]:
    if not pool_enabled:
        return False, "pool_disabled"
    if bool(row.is_deleted):
        return False, "deleted"
    if not bool(row.enabled):
        return False, "disabled"
    if row.health == ProxyHealth.DEAD:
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


def list_fetch_routes(
    context: Any, _arguments: dict[str, object] | None = None
) -> dict[str, object]:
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
    routes: list[dict[str, object]] = [primary, secondary, *endpoint_routes]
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
        "routes": routes,
    }


def _resolve_fetch_route(
    context: Any, route_id: str
) -> tuple[_ResolvedFetchRoute | None, dict[str, object] | None]:
    normalized = route_id.strip() or DIRECT_FETCH_ROUTE_ID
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


def _catalog_default_fetch_route_id(context: Any) -> str:
    catalog = list_fetch_routes(context)
    if catalog.get("status") != "ok":
        return DIRECT_FETCH_ROUTE_ID
    route_id = str(catalog.get("default_route_id") or "").strip()
    if route_id not in {DIRECT_FETCH_ROUTE_ID, AUTO_POOL_FETCH_ROUTE_ID}:
        return DIRECT_FETCH_ROUTE_ID
    return route_id


def _catalog_retry_fetch_route_id(context: Any, failed_route_id: str) -> str | None:
    """Return one different, currently advertised, credential-safe route."""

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


def _route_error_with_recovery(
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
    retry_route_id = _catalog_retry_fetch_route_id(context, failed_route_id)
    if retry_route_id is not None:
        payload["retry_route_id"] = retry_route_id
        payload["recovery"] = _FETCH_ROUTE_RECOVERY
    return payload


def fetch_live_url(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Fetch or continue one bounded in-memory live response observation."""
    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}
    body_arguments = _body_arguments(arguments)
    if isinstance(body_arguments, dict):
        return body_arguments
    body_offset, body_chars, body_queries, match_limit, match_context_chars = (
        body_arguments
    )
    raw_url = arguments.get("url")
    url = raw_url if type(raw_url) is str else ""
    requested_handle = str(arguments.get("response_handle") or "").strip()
    if requested_handle:
        if url:
            return {"status": "error", "error": "ambiguous_live_response"}
        if "request_headers" in arguments:
            return {"status": "error", "error": "request_headers_url_only"}
        cache = _response_cache(context)
        cached = None if cache is None else cache.get(requested_handle)
        if not isinstance(cached, _CachedLiveResponse):
            return {
                "status": "error",
                "error": "unknown_response_handle",
                "recovery": _UNKNOWN_RESPONSE_HANDLE_RECOVERY,
            }
        payload = dict(cached.payload)
        _render_body_observation(
            payload,
            cached.body,
            offset=body_offset,
            chars=body_chars,
            queries=body_queries,
            match_limit=match_limit,
            match_context_chars=match_context_chars,
            include_chunk=(
                not body_queries
                or "body_offset" in arguments
                or "body_chars" in arguments
            ),
        )
        return payload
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
        require_public_http_url(url)
    except NetworkTargetBlocked as exc:
        return _network_target_error(exc)
    if transport not in _VALID_TRANSPORTS:
        return {
            "status": "error",
            "error": "invalid_transport",
            "transport": transport[:40],
        }
    raw_route_id = arguments.get("route_id")
    route_id = str(raw_route_id or "").strip()
    if not route_id:
        route_id = _catalog_default_fetch_route_id(context)
    route, route_error = _resolve_fetch_route(context, route_id)
    if route_error is not None:
        return _route_error_with_recovery(context, route_id, route_error)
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
            # Chromium owns both its sockets and proxy CONNECT/hostname
            # resolution.  Until it can consume the same numeric-target
            # transport as HTTP exploration, browser authoring fails closed.
            raise NetworkTargetBlocked("connection_pin_unavailable")
        else:
            from webarchiver.capture.requests_capture import fetch_url

            fetch_kwargs: dict[str, object] = {
                "proxy": route.proxy_url,
                "url_validator": require_public_http_url,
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
            capture_result = fetch_url(url, **fetch_kwargs)
        require_public_http_url(capture_result.final_url or url)
    except NetworkTargetBlocked as exc:
        # Redirect targets are screened by an HTTP request hook or browser
        # routing. Direct HTTP additionally pins every newly created socket;
        # browser and proxy paths fail closed unless their separate boundary is
        # available.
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
        captured_bytes, decoded_body, observation, hash_basis = (
            _capture_body_observation(capture_result)
        )
        payload["body_observation"] = observation
        payload["body_text_available"] = decoded_body is not None
        if captured_bytes is not None:
            payload["body_bytes"] = len(captured_bytes)
            payload["body_sha256"] = hashlib.sha256(captured_bytes).hexdigest()
            payload["body_sha256_basis"] = hash_basis
        if decoded_body is not None:
            _cache_response(context, payload, decoded_body)
            _render_body_observation(
                payload,
                decoded_body,
                offset=body_offset,
                chars=body_chars,
                queries=body_queries,
                match_limit=match_limit,
                match_context_chars=match_context_chars,
                include_chunk=True,
            )
        elif body_queries:
            payload["body_query_unavailable"] = "body_text_unavailable"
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


def _publish_successful_provenance(
    provenance: LiveFetchProvenance,
    capture_result: Any,
    *,
    final_url: str,
    transport: str,
    request_headers_present: bool,
) -> None:
    """Publish only bounded facts produced by one successful host fetch."""

    # Request headers are model-authored and can influence redirects or a
    # reflected response body.  The tool contract therefore treats a
    # header-shaped fetch as evidence for that one already-admitted URL only;
    # it must not mint any new final/redirect/resource/body URL authority.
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
        from webarchiver.site_ai.discovery import discover_urls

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
    "DIRECT_FETCH_ROUTE_ID",
    "LIVE_EXPLORE_ENV",
    "fetch_live_url",
    "live_response_samples",
    "list_fetch_routes",
    "live_explore_enabled",
]
