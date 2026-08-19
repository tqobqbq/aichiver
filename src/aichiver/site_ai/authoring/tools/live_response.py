"""Bounded in-memory observations for authoring live responses."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any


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


@dataclass(frozen=True, slots=True)
class BodyRequest:
    offset: int
    chars: int
    queries: tuple[str, ...]
    match_limit: int
    match_context_chars: int


@dataclass(frozen=True, slots=True)
class _CachedLiveResponse:
    payload: dict[str, object]
    body: str


def parse_body_request(
    arguments: dict[str, object],
) -> BodyRequest | dict[str, object]:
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
    return BodyRequest(
        offset=raw_offset,
        chars=raw_chars,
        queries=queries,
        match_limit=raw_match_limit,
        match_context_chars=raw_context,
    )


def continue_response(
    context: Any,
    handle: str,
    request: BodyRequest,
    *,
    include_chunk: bool,
) -> dict[str, object]:
    cache = _response_cache(context)
    cached = None if cache is None else cache.get(handle)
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
        request=request,
        include_chunk=include_chunk,
    )
    return payload


def observe_response(
    context: Any,
    payload: dict[str, object],
    capture_result: Any,
    request: BodyRequest,
) -> None:
    """Add bounded body facts from one completed transport response."""

    title = _title_of(capture_result.html)
    if title:
        payload["title"] = title
    captured_bytes, decoded_body, observation = capture_body_observation(
        capture_result
    )
    payload["body_observation"] = observation
    payload["body_text_available"] = decoded_body is not None
    if captured_bytes is not None:
        payload["body_bytes"] = len(captured_bytes)
    if decoded_body is not None:
        cache_response(context, payload, decoded_body)
        _render_body_observation(
            payload,
            decoded_body,
            request=request,
            include_chunk=True,
        )
    elif request.queries:
        payload["body_query_unavailable"] = "body_text_unavailable"


def capture_body_observation(
    capture_result: Any,
) -> tuple[bytes | None, str | None, str]:
    """Return captured bytes, optional decoded text, and observation kind."""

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
        )
    if decoded_text is not None:
        return (
            decoded_text.encode("utf-8", errors="surrogateescape"),
            decoded_text,
            "text",
        )
    return None, None, "unavailable"


def cache_response(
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
    """Resolve current-session handles for host-side authoring tools."""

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


def _render_body_observation(
    payload: dict[str, object],
    text: str,
    *,
    request: BodyRequest,
    include_chunk: bool,
) -> None:
    payload["body_total_chars"] = len(text)
    if include_chunk:
        chunk, next_offset = _body_chunk(
            text,
            offset=request.offset,
            chars=request.chars,
        )
        payload["body_offset"] = request.offset
        payload["body_chars"] = len(chunk)
        payload["next_body_offset"] = next_offset
        if chunk:
            if request.offset == 0:
                payload["body_head"] = chunk
            payload["body_chunk"] = chunk
    if request.queries:
        payload.update(
            _body_query_observation(
                text,
                request.queries,
                limit=request.match_limit,
                context_chars=request.match_context_chars,
            )
        )


def _body_chunk(text: str, *, offset: int, chars: int) -> tuple[str, int | None]:
    if offset >= len(text):
        return "", None
    chunk = text[offset : offset + chars]
    next_offset = offset + len(chunk)
    return chunk, next_offset if next_offset < len(text) else None


def _body_query_observation(
    text: str,
    queries: tuple[str, ...],
    *,
    limit: int,
    context_chars: int,
) -> dict[str, object]:
    """Search one cached body and share bounded context across literals."""

    offsets_by_query: list[list[int]] = []
    source_truncated: list[bool] = []
    for query in queries:
        offsets, truncated = _body_match_offsets(text, query, limit=limit)
        offsets_by_query.append(offsets)
        source_truncated.append(truncated)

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
        output_chars = sum(
            interval_end - interval_start
            for interval_start, interval_end in proposed
        )
        if output_chars <= _BODY_MATCH_OUTPUT_MAX_CHARS:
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


def _body_match_offsets(
    text: str,
    query: str,
    *,
    limit: int,
) -> tuple[list[int], bool]:
    matches: list[int] = []
    offset = 0
    while True:
        found = text.find(query, offset)
        if found < 0:
            return matches, False
        if len(matches) >= limit:
            return matches, True
        matches.append(found)
        offset = found + max(1, len(query))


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


__all__ = [
    "BodyRequest",
    "cache_response",
    "capture_body_observation",
    "continue_response",
    "live_response_samples",
    "observe_response",
    "parse_body_request",
]
