from __future__ import annotations

import re

from sqlalchemy.orm import Session

from aichiver.capture_identity import capture_finished_at, capture_id_wire, parse_capture_id_wire
from aichiver.db.models import GetUrlState
from aichiver.replay import capture_lookup
from aichiver.search.query import SearchFilters
from aichiver.time import unix_seconds

_SEARCH_SNIPPET_CONTEXT_BEFORE = 60
_SEARCH_SNIPPET_CONTEXT_AFTER = 100
_FIELD_RANK_WEIGHTS = {
    "final_url": 100,
    "original_url": 90,
    "last_processing_error_kind": 80,
    "http_status": 30,
    "last_http_status": 30,
}


def _value_text(value: object) -> str | None:
    if value is None:
        return None
    enum_value = getattr(value, "value", value)
    return str(enum_value)


def _search_fields(
    *,
    row: object,
    original_url: str,
    url_state: GetUrlState | None,
) -> list[tuple[str, str]]:
    final_url = getattr(row, "final_url_override", None) or original_url
    fields = [
        ("final_url", _value_text(final_url)),
        ("http_status", _value_text(getattr(row, "http_status", None))),
        ("original_url", original_url),
        ("last_http_status", _value_text(getattr(url_state, "last_http_status", None))),
        (
            "last_processing_error_kind",
            _value_text(
                getattr(url_state, "last_processing_error_kind", None)
            ),
        ),
    ]
    return [(name, value) for name, value in fields if value]


def _matched_fields(fields: list[tuple[str, str]], needle: str) -> list[tuple[str, str]]:
    terms = _query_terms(needle)
    if not terms:
        return []
    return [(name, value) for name, value in fields if _matches_any_query_term(value, terms)]


def _query_terms(needle: str) -> list[str]:
    return [term for term in re.findall(r"\w+", needle.casefold()) if term]


def _matches_any_query_term(value: str | None, terms: list[str]) -> bool:
    if not value:
        return False
    haystack = value.casefold()
    return any(term in haystack for term in terms)


def _matched_query_terms(value: str | None, terms: list[str]) -> list[str]:
    if not value:
        return []
    haystack = value.casefold()
    return [term for term in dict.fromkeys(terms) if term in haystack]


def _term_field_matches(fields: list[tuple[str, str]], terms: list[str]) -> list[dict[str, object]]:
    matches: list[dict[str, object]] = []
    for term in dict.fromkeys(terms):
        matched_fields = [name for name, value in fields if term in value.casefold()]
        if matched_fields:
            matches.append({"term": term, "fields": list(dict.fromkeys(matched_fields))})
    return matches


def _rank_diagnostics(field_names: list[str]) -> dict[str, object]:
    matched_fields = [
        {"field": name, "weight": _FIELD_RANK_WEIGHTS.get(name, 1)}
        for name in dict.fromkeys(field_names)
    ]
    field_score = sum(item["weight"] for item in matched_fields)
    return {
        "matched_fields": matched_fields,
        "field_score": field_score,
        "topic_bonus": 0,
        "total_rank": field_score,
    }


def _result_sort_key(item: dict) -> tuple[int, str, int, str]:
    rank = item.get("rank", 0)
    capture_id = item.get("capture_id", "")
    return (
        rank if isinstance(rank, int) else 0,
        str(item.get("captured_at") or ""),
        parse_capture_id_wire(capture_id) if isinstance(capture_id, str) else -1,
        str(item.get("capture_kind") or ""),
    )


def _sort_search_results(items: list[dict]) -> list[dict]:
    return sorted(items, key=_result_sort_key, reverse=True)


def summarize_search_facets(items: list[dict]) -> dict[str, list[dict[str, object]]]:
    capture_kind_counts: dict[str, int] = {}
    http_status_counts: dict[str, int] = {}
    matched_field_counts: dict[str, int] = {}
    search_source_counts: dict[str, int] = {}
    for item in items:
        _increment_facet(capture_kind_counts, _facet_value(item.get("capture_kind")))
        _increment_facet(http_status_counts, _facet_value(item.get("http_status")))
        matched_fields = item.get("matched_fields")
        if isinstance(matched_fields, list):
            for field in matched_fields:
                _increment_facet(matched_field_counts, _facet_value(field))
        _increment_facet(search_source_counts, _facet_value(item.get("search_source") or "metadata"))
    return {
        "capture_kind": _facet_items(capture_kind_counts),
        "http_status": _facet_items(http_status_counts),
        "matched_fields": _facet_items(matched_field_counts),
        "search_source": _facet_items(search_source_counts),
    }


def _increment_facet(counts: dict[str, int], value: str) -> None:
    counts[value] = counts.get(value, 0) + 1


def _facet_value(value: object) -> str:
    text = _value_text(value)
    return text if text is not None else "unknown"


def _facet_items(counts: dict[str, int]) -> list[dict[str, object]]:
    return [
        {"value": value, "count": count}
        for value, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _build_snippet(value: str | None, needle: str, terms: list[str] | None = None) -> str | None:
    if not value:
        return None
    if not needle:
        return value[: _SEARCH_SNIPPET_CONTEXT_BEFORE + _SEARCH_SNIPPET_CONTEXT_AFTER]
    index, match_length = _snippet_match(value, needle, terms or _query_terms(needle))
    if index < 0:
        return value[: _SEARCH_SNIPPET_CONTEXT_BEFORE + _SEARCH_SNIPPET_CONTEXT_AFTER]
    start = max(0, index - _SEARCH_SNIPPET_CONTEXT_BEFORE)
    end = min(len(value), index + match_length + _SEARCH_SNIPPET_CONTEXT_AFTER)
    snippet = value[start:end]
    if start > 0:
        snippet = f"...{snippet}"
    if end < len(value):
        snippet = f"{snippet}..."
    return snippet


def _snippet_match(value: str, needle: str, terms: list[str]) -> tuple[int, int]:
    haystack = value.casefold()
    phrase = needle.casefold()
    phrase_index = haystack.find(phrase)
    if phrase_index >= 0:
        return phrase_index, len(needle)
    term_matches = [(index, len(term)) for term in dict.fromkeys(terms) if (index := haystack.find(term)) >= 0]
    if not term_matches:
        return -1, 0
    return min(term_matches, key=lambda item: item[0])


def search_captures(
    db: Session,
    query_text: str,
    *,
    filters: SearchFilters | None = None,
    topic: str | None = None,
    deduplicate: bool = False,
) -> list[dict]:
    needle = query_text.casefold().strip()
    filters = filters or SearchFilters()
    selections: list[capture_lookup.ReplaySelection] = []
    if filters.capture_kind in {None, "get"}:
        selections.extend(
            capture_lookup.recent_capture_selections(
                db,
                capture_kind="get",
                limit=200,
            )
        )
    if filters.capture_kind in {None, "post"}:
        selections.extend(
            capture_lookup.recent_capture_selections(
                db,
                capture_kind="post",
                limit=200,
            )
        )
    get_url_ids = {
        int(selection.url.id)
        for selection in selections
        if selection.kind == "get"
    }
    states = (
        {
            int(state.url_id): state
            for state in db.query(GetUrlState)
            .filter(GetUrlState.url_id.in_(get_url_ids))
            .populate_existing()
            .all()
        }
        if get_url_ids
        else {}
    )
    items: list[dict] = []
    query_terms = _query_terms(needle)
    for selection in selections:
        row = selection.capture
        url_row = selection.url
        original_url = selection.original_url
        kind = selection.kind
        url_state = states.get(int(url_row.id)) if kind == "get" else None
        if not _matches_row_filters(
            row,
            kind=kind,
            original_url=original_url,
            filters=filters,
        ):
            continue
        fields = _search_fields(
            row=row,
            original_url=original_url,
            url_state=url_state,
        )
        matches = _matched_fields(fields, needle)
        if needle and not matches:
            continue
        matched_field_names = [name for name, _value in matches]
        rank_diagnostics = _rank_diagnostics(matched_field_names)
        final_url = row.final_url_override or original_url
        if kind == "get":
            last_http_status = getattr(url_state, "last_http_status", None)
            last_processing_error_kind = getattr(
                url_state,
                "last_processing_error_kind",
                None,
            )
        elif kind == "post":
            last_http_status = None
            last_processing_error_kind = None
        else:  # pragma: no cover - rows_with_kind is constructed just above.
            raise RuntimeError("search capture kind is invalid")
        snippet_source = matches[0][1] if matches else final_url
        items.append(
            {
                "capture_id": capture_id_wire(int(row.id)),
                "capture_kind": kind,
                "captured_at": unix_seconds(capture_finished_at(int(row.id))),
                "final_url": final_url,
                "http_status": row.http_status,
                "original_url": original_url,
                "last_http_status": last_http_status,
                "last_processing_error_kind": last_processing_error_kind,
                "matched_fields": matched_field_names,
                "rank": rank_diagnostics["total_rank"],
                "rank_diagnostics": rank_diagnostics,
                "snippet": _build_snippet(snippet_source, needle, query_terms),
                "snippet_diagnostics": {
                    "source_field": matches[0][0] if matches else "final_url",
                    "matched_terms": _matched_query_terms(snippet_source, query_terms),
                    "term_field_matches": _term_field_matches(fields, query_terms),
                },
                "search_source": "metadata",
            }
        )
    return _sort_search_results(items)


def _matches_row_filters(
    row: object,
    *,
    kind: str,
    original_url: str,
    filters: SearchFilters,
) -> bool:
    if filters.capture_kind and kind != filters.capture_kind:
        return False
    if filters.url_id is not None and getattr(row, "url_id", None) != filters.url_id:
        return False
    if filters.url_contains:
        haystack = "\n".join(
            value
            for value in [
                _value_text(getattr(row, "final_url_override", None)),
                original_url,
            ]
            if value
        ).lower()
        if filters.url_contains.lower() not in haystack:
            return False
    return True
