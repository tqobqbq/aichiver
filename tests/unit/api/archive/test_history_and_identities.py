from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from aichiver.api.archive import history as archive_history
from aichiver.api.archive import identities as archive_identities
from aichiver.api.archive import schemas as archive_schemas
from aichiver.api.archive.schemas import CAPTURE_GRAPH_UNAVAILABLE
from aichiver.api.pagination import CursorError, decode_cursor, encode_cursor
from aichiver.archive import queries as archive_queries
from aichiver.archive.replay.capture_lookup import ReplaySelection
from aichiver.artifact_identity import artifact_content_hash, artifact_content_key
from aichiver.artifact_locator import pack_artifact_id
from aichiver.capture_identity import pack_capture_id
from aichiver.db.models import Artifact, GetCapture, GetUrl, PostCapture, PostUrl
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.time import PROJECT_EPOCH_UNIX_SECOND
from aichiver.url_identity import path_digest

CAPTURE_FILTERS = dict(apex_domain_id=None, q="", match="exact", http_status=None, from_second=None, to_second=None)

URL_SEARCH_FILTERS = {
    "search": "", "match": "exact",
    "capture_kind": "all",
    "http_status": None,
    "from_second": None,
    "to_second": None,
}


def _pure_selection(
    kind: str, *, capture_id: int, url_id: int, path: str,
) -> ReplaySelection:
    url_fields = {
        "id": url_id, "full_domain_id": 1, "is_https": True, "path": path,
    }
    response = Artifact(
        id=pack_artifact_id(1, capture_id >> 32),
        content_key=artifact_content_key(b"response"),
    )
    if kind == "get":
        url = GetUrl(**url_fields)
        capture = GetCapture(
            id=capture_id, url_id=url_id, artifact_id=response.id,
            content_type_code=1, http_status=200,
        )
        request_artifact = None
        request_content_type = None
    else:
        url = PostUrl(**url_fields, request_content_type_code=2)
        request_artifact = Artifact(
            id=pack_artifact_id(2, capture_id >> 32),
            content_key=artifact_content_key(b"{}"),
        )
        capture = PostCapture(
            id=capture_id, url_id=url_id, request_artifact_id=request_artifact.id,
            response_artifact_id=response.id, content_type_code=1, http_status=202,
        )
        request_content_type = "application/json"
    return ReplaySelection(
        kind=kind, capture=capture, url=url, artifact=response,
        original_url=f"https://example.com{path}",
        capture_second=PROJECT_EPOCH_UNIX_SECOND + (capture_id >> 32),
        response_content_type="text/html", request_artifact=request_artifact,
        request_content_type=request_content_type,
    )


@pytest.mark.parametrize("kind", ["get", "post"])
def test_archive_history_verifies_only_the_selected_identity_display_page(monkeypatch, kind):
    ids = [pack_capture_id(second, 0, 125) for second in (1_003, 1_002, 1_000)]
    calls = []
    loader_calls = []

    def capture_ids(_db, **kwargs):
        calls.append(kwargs)
        return [SimpleNamespace(kind=kind, id=value, url_id=11) for value in ids]

    def load(_db, *, capture_kind, capture_ids):
        loader_calls.append((capture_kind, capture_ids))
        return [
            _pure_selection(kind, capture_id=capture_id, url_id=11, path="/page")
            for capture_id in capture_ids
        ]

    monkeypatch.setattr(archive_queries, "capture_candidates", capture_ids)
    monkeypatch.setattr(archive_schemas, "capture_selections", load)
    payload = archive_history.list_captures(
        apex_domain_id=None, q="", match="exact", http_status=None, from_second=None, to_second=None,
        capture_kind=kind, url_id=11, cursor=None, limit=2, offset=0, db=object(),
    )

    assert calls[0]["kinds"] == [kind]
    assert calls[0]["url_id"] == 11
    assert loader_calls == [(kind, ids[:2])]
    assert [(item["kind"], item["id"]) for item in payload["items"]] == [
        (kind, str(capture_id)) for capture_id in ids[:2]
    ]
    assert payload["items"][0]["url"] == "https://example.com/page"
    assert payload["has_more"] is True
    assert "identities" not in payload
    assert decode_cursor(
        payload["next_cursor"], "captures",
        filters={"capture_kind": kind, "url_id": 11, **CAPTURE_FILTERS},
    ) == {"id": ids[1], "kind": kind}
    item = payload["items"][0]
    assert item["started_at"] == PROJECT_EPOCH_UNIX_SECOND + 1_001
    assert item["finished_at"] == PROJECT_EPOCH_UNIX_SECOND + 1_003
    assert item["duration_seconds"] == 1.25
    assert "replay_url" not in item
    if kind == "post":
        assert item["request_content_type"] == "application/json"
        assert item["request_body_digest"] == artifact_content_hash(artifact_content_key(b"{}")).hex()
        assert item["request_body_size"] == 2


@pytest.mark.parametrize("failure", ["foreign_identity", "incomplete_post", "invalid_capture_id"])
def test_archive_history_maps_invalid_capture_graphs_to_503(monkeypatch, failure):
    capture_id = pack_capture_id(1_003, 0, 1)
    monkeypatch.setattr(archive_queries, "capture_candidates", lambda *_args, **_kwargs: [SimpleNamespace(id=capture_id, url_id=11, kind="post")])

    def load(*_args, **_kwargs):
        if failure == "incomplete_post":
            raise archive_schemas.ReplayGraphError("POST request graph is incomplete")
        if failure == "invalid_capture_id":
            raise ValueError("Capture uses an unsupported generator slot")
        return [_pure_selection("post", capture_id=capture_id, url_id=99, path="/page")]

    monkeypatch.setattr(archive_schemas, "capture_selections", load)
    with pytest.raises(HTTPException) as raised:
        archive_history.list_captures(
        apex_domain_id=None, q="", match="exact", http_status=None, from_second=None, to_second=None,
            capture_kind="post", url_id=11, cursor=None, limit=2, offset=0, db=object(),
        )
    assert raised.value.status_code == 503
    assert raised.value.detail == CAPTURE_GRAPH_UNAVAILABLE


def test_archive_history_preserves_failed_capture_detail():
    selection = _pure_selection("get", capture_id=pack_capture_id(1_003, 0, 25), url_id=11, path="/page")
    selection.capture.artifact_id = None
    selection.capture.http_status = None
    selection.capture.error_kind = "network_error"
    selection.capture.error_message = "connection refused"

    payload = archive_history._history_item(selection)

    assert payload["artifact_id"] is None
    assert payload["http_status"] is None
    assert payload["error_kind"] == "network_error"
    assert payload["error_message"] == "connection refused"
    assert payload["duration_seconds"] == 0.25
    assert {"status", "artifact_available", "replay_url"}.isdisjoint(payload)


@pytest.mark.parametrize("kind,url_id", [("post", 11), ("get", 12)])
def test_archive_history_cursor_is_bound_to_kind_and_url_id(kind, url_id):
    cursor = encode_cursor(
        "captures", {"id": pack_capture_id(1_003, 0, 1)},
        filters={"capture_kind": "get", "url_id": 11, **CAPTURE_FILTERS},
    )
    with pytest.raises(CursorError, match="current filters"):
        archive_history.list_captures(
        apex_domain_id=None, q="", match="exact", http_status=None, from_second=None, to_second=None,
            capture_kind=kind, url_id=url_id, cursor=cursor, limit=2, offset=0, db=object(),
        )


@pytest.mark.parametrize("position", [True, -1, 1 << 63, "1"])
def test_archive_history_rejects_invalid_cursor_identity(position):
    cursor = encode_cursor(
        "captures", {"id": position, "kind": "get"},
        filters={"capture_kind": "get", "url_id": 1, **CAPTURE_FILTERS},
    )
    with pytest.raises(CursorError):
        archive_history.list_captures(
        apex_domain_id=None, q="", match="exact", http_status=None, from_second=None, to_second=None,
            capture_kind="get", url_id=1, cursor=cursor, limit=1, offset=0, db=object(),
        )


def test_archive_url_search_verifies_only_displayed_candidates(monkeypatch):
    candidates = [
        archive_queries.UrlIdentityCandidate(
            kind=kind, url_id=url_id, capture_id=pack_capture_id(2_000 + url_id, 0, 1),
        )
        for kind, url_id in (("get", 1), ("get", 3), ("post", 2), ("post", 4))
    ]
    selections = {
        (item.kind, item.capture_id): _pure_selection(
            item.kind, capture_id=item.capture_id, url_id=item.url_id,
            path=f"/{item.kind}-{item.url_id}",
        )
        for item in candidates
    }
    loader_calls = []

    def load(_db, *, capture_kind, capture_ids):
        loader_calls.append((capture_kind, capture_ids))
        return [selections[(capture_kind, capture_id)] for capture_id in capture_ids]

    monkeypatch.setattr(
        archive_queries, "url_identity_page",
        lambda _db, **_kwargs: sorted(candidates, key=lambda item: (item.url_id, item.kind), reverse=True),
    )
    monkeypatch.setattr(archive_schemas, "capture_selections", load)
    payload = _search_all_urls(cursor=None, limit=2)

    assert loader_calls == [("get", [candidates[1].capture_id]), ("post", [candidates[3].capture_id])]
    assert [(item["kind"], item["id"]) for item in payload["items"]] == [("post", 4), ("get", 3)]
    assert payload["items"][0]["request_content_type"] == "application/json"
    assert "request_content_type_code" not in payload["items"][0]
    assert payload["has_more"] is True


def test_archive_url_search_cursor_is_bound_to_normalized_filters():
    cursor = encode_cursor(
        "archive-url-identities", {"id": 9, "kind": "post"},
        filters={**URL_SEARCH_FILTERS, "search": "old query"},
    )
    with pytest.raises(CursorError, match="current filters"):
        archive_identities.search_url_identities(
            q="new query", capture_kind="all", http_status=None,
            from_second=None, to_second=None, cursor=cursor, limit=2, offset=0, db=object(),
        )


def _search_all_urls(*, cursor: str | None, limit: int) -> dict[str, object]:
    return archive_identities.search_url_identities(
        q="", capture_kind="all", http_status=None, from_second=None,
        to_second=None, cursor=cursor, limit=limit, offset=0, db=object(),
    )


def test_archive_url_search_pages_signed_ids_with_a_shared_position(monkeypatch):
    candidates = [
        archive_queries.UrlIdentityCandidate(kind=kind, url_id=url_id, capture_id=pack_capture_id(3_000 + index, 0, 1))
        for index, (kind, url_id) in enumerate((("get", SIGNED_INT32_MIN), ("get", 0), ("post", -1)))
    ]
    selections = {
        (item.kind, item.capture_id): _pure_selection(
            item.kind, capture_id=item.capture_id, url_id=item.url_id, path=f"/{item.kind}{item.url_id}",
        )
        for item in candidates
    }
    calls = []

    def load_candidates(_db, *, before, limit, **_kwargs):
        calls.append(before)
        return sorted([
            item for item in candidates
            if before is None or item.url_id < before[0] or (item.url_id == before[0] and item.kind > before[1])
        ], key=lambda item: (-item.url_id, item.kind))[:limit + 1]

    monkeypatch.setattr(archive_queries, "url_identity_page", load_candidates)
    monkeypatch.setattr(
        archive_schemas, "capture_selections",
        lambda _db, *, capture_kind, capture_ids: [selections[(capture_kind, capture_id)] for capture_id in capture_ids],
    )
    pages = [_search_all_urls(cursor=None, limit=1)]
    while pages[-1]["next_cursor"] is not None:
        pages.append(_search_all_urls(cursor=pages[-1]["next_cursor"], limit=1))

    assert [(item["kind"], item["id"]) for page in pages for item in page["items"]] == [
        ("get", 0), ("post", -1), ("get", SIGNED_INT32_MIN),
    ]
    assert calls == [None, (0, "get"), (-1, "post")]
    assert decode_cursor(pages[0]["next_cursor"], "archive-url-identities", filters=URL_SEARCH_FILTERS) == {
        "id": 0, "kind": "get",
    }


@pytest.mark.parametrize("position", [SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1, True, "1"])
def test_archive_url_search_cursor_rejects_non_int32_url_ids(position):
    cursor = encode_cursor(
        "archive-url-identities", {"id": position, "kind": "post"}, filters=URL_SEARCH_FILTERS,
    )
    with pytest.raises(CursorError):
        _search_all_urls(cursor=cursor, limit=1)


@pytest.mark.parametrize("kind", [None, "invalid", [], 1])
def test_archive_url_search_cursor_rejects_invalid_kinds(kind):
    cursor = encode_cursor(
        "archive-url-identities", {"id": 1, "kind": kind}, filters=URL_SEARCH_FILTERS,
    )
    with pytest.raises(CursorError):
        _search_all_urls(cursor=cursor, limit=1)


def test_archive_url_search_ignores_missing_lookahead_graph(monkeypatch):
    candidates = [
        archive_queries.UrlIdentityCandidate(kind="get", url_id=url_id, capture_id=pack_capture_id(2_000 + url_id, 0, 1))
        for url_id in (1, 2)
    ]
    first = candidates[0]
    monkeypatch.setattr(archive_queries, "url_identity_page", lambda *_args, **_kwargs: candidates)
    monkeypatch.setattr(archive_schemas, "capture_selections", lambda *_args, **_kwargs: [
        _pure_selection("get", capture_id=first.capture_id, url_id=first.url_id, path=f"/get-{first.url_id}"),
    ])

    payload = archive_identities.search_url_identities(
        q="", capture_kind="get", http_status=None, from_second=None,
        to_second=None, cursor=None, limit=1, offset=0, db=object(),
    )
    assert [item["id"] for item in payload["items"]] == [first.url_id]
    assert payload["has_more"] is True


def _post_candidate_statement(*, before_id: int | None = None, search: str = "", match="exact"):
    return archive_queries.url_identity_candidate_statement(
        kind="post", url_model=PostUrl, capture_model=PostCapture,
        before=None if before_id is None else (before_id, "post"), search=search, http_status=202,
        from_second=None, to_second=None, limit=12, match=match,
    )


def test_archive_url_candidate_query_uses_one_bounded_lateral_index_probe():
    sql = str(_post_candidate_statement(before_id=7).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True},
    ))
    assert "JOIN LATERAL" in sql
    assert "post_captures.url_id = post_urls.id" in sql
    assert "post_captures.http_status = 202" in sql
    assert "ORDER BY post_captures.id DESC" in sql
    assert "LIMIT 1" in sql
    assert sql.rstrip().endswith("LIMIT 13")


def test_archive_url_candidate_query_bounds_only_an_advanced_cursor():
    assert "post_urls.id <" not in str(_post_candidate_statement())
    compiled = _post_candidate_statement(before_id=SIGNED_INT32_MIN).compile(dialect=postgresql.dialect())
    assert "post_urls.id <" in str(compiled)
    assert SIGNED_INT32_MIN in compiled.params.values()


def test_archive_url_search_uses_exact_canonical_identity_for_absolute_urls():
    compiled = _post_candidate_statement(search="HTTPS://WWW.EXAMPLE.COM/page?x=1#fragment").compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "ILIKE" not in sql
    assert "post_urls.path_digest =" in sql
    assert "post_urls.path =" in sql
    assert "post_urls.is_https IS true" in sql
    assert {"example.com", "www", "/page?x=1", path_digest("/page?x=1")} <= set(compiled.params.values())


def test_archive_url_search_matches_host_and_path_with_literal_wildcards():
    compiled = _post_candidate_statement(search="example.com/a%_\\b", match="contains").compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "concat(concat_ws(" in sql
    assert sql.count("ILIKE") == 1
    assert "example.com//a/%/_\\b" in compiled.params.values()
