from __future__ import annotations

from aichiver.api.archive import schemas as archive_schemas

import pytest

from fastapi import HTTPException

from sqlalchemy.dialects import postgresql

from aichiver.artifact_identity import artifact_content_hash, artifact_content_key

from aichiver.artifact_locator import pack_artifact_id

from aichiver.api.pagination import decode_cursor, encode_cursor

from aichiver.api.archive import history as archive_history

from aichiver.api.archive import identities as archive_identities

from aichiver.api.archive.schemas import CAPTURE_GRAPH_UNAVAILABLE

from aichiver.archive import queries as archive_queries

from aichiver.capture_identity import pack_capture_id

from aichiver.db.models import Artifact, GetCapture, GetUrl, PostCapture, PostUrl

from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN

from aichiver.archive.replay.capture_lookup import ReplaySelection

from aichiver.time import PROJECT_EPOCH_UTC, unix_seconds


EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)

URL_SEARCH_FILTERS = {
    "search": "",
    "capture_kind": "all",
    "http_status": None,
    "from_second": None,
    "to_second": None,
}


def _pure_url_row(kind: str, *, url_id: int, path: str):
    common = {
        "id": url_id,
        "full_domain_id": 1,
        "is_https": True,
        "path": path,
    }
    if kind == "get":
        return GetUrl(**common)
    return PostUrl(**common, request_content_type_code=2)


def _pure_selection(
    kind: str,
    *,
    capture_id: int,
    url_id: int,
    path: str,
    request_graph: bool = True,
) -> ReplaySelection:
    original_url = f"https://example.com{path}"
    url = _pure_url_row(kind, url_id=url_id, path=path)
    response = Artifact(
        id=pack_artifact_id(1, capture_id >> 32),
        content_key=artifact_content_key(b"response"),
    )
    if kind == "get":
        capture = GetCapture(
            id=capture_id,
            url_id=url_id,
            artifact_id=response.id,
            content_type_code=1,
            http_status=200,
        )
        request_artifact = None
        request_content_type = None
    else:
        request_artifact = (
            Artifact(
                id=pack_artifact_id(2, capture_id >> 32),
                content_key=artifact_content_key(b"{}"),
            )
            if request_graph
            else None
        )
        capture = PostCapture(
            id=capture_id,
            url_id=url_id,
            request_artifact_id=(
                request_artifact.id
                if request_artifact is not None
                else pack_artifact_id(2, capture_id >> 32)
            ),
            response_artifact_id=response.id,
            content_type_code=1,
            http_status=202,
        )
        request_content_type = "application/json" if request_graph else None
    return ReplaySelection(
        kind=kind,
        capture=capture,
        url=url,
        artifact=response,
        original_url=original_url,
        capture_second=EPOCH_UNIX_SECOND + (capture_id >> 32),
        response_content_type="text/html",
        request_artifact=request_artifact,
        request_content_type=request_content_type,
    )


def test_archive_history_batch_verifies_each_kind_including_lookahead(
    monkeypatch,
) -> None:
    url = "https://example.com/page"
    get_new = pack_capture_id(1_003, 0, 1)
    get_lookahead = pack_capture_id(1_000, 0, 1)
    post_id = pack_capture_id(1_002, 0, 1)
    get_url = _pure_url_row("get", url_id=11, path="/page")
    post_url = _pure_url_row("post", url_id=22, path="/page")
    selections = {
        get_new: _pure_selection(
            "get",
            capture_id=get_new,
            url_id=11,
            path="/page",
        ),
        get_lookahead: _pure_selection(
            "get",
            capture_id=get_lookahead,
            url_id=11,
            path="/page",
        ),
        post_id: _pure_selection(
            "post",
            capture_id=post_id,
            url_id=22,
            path="/page",
        ),
    }
    loader_calls: list[tuple[str, tuple[int, ...]]] = []

    monkeypatch.setattr(archive_history, "get_url_rows", lambda _db, _url: (get_url,))
    monkeypatch.setattr(
        archive_queries,
        "post_urls_for_identity",
        lambda _db, _url: (post_url,),
    )

    def capture_ids(_db, *, kind, **_kwargs):
        return [get_new, get_lookahead] if kind == "get" else [post_id]

    def load(_db, *, capture_kind, capture_ids):
        ids = tuple(capture_ids)
        loader_calls.append((capture_kind, ids))
        return [selections[capture_id] for capture_id in ids]

    monkeypatch.setattr(archive_queries, "history_capture_ids", capture_ids)
    monkeypatch.setattr(archive_schemas, "capture_selections", load)

    payload = archive_history.url_capture_history(
        url=url,
        capture_kind="all",
        http_status=None,
        from_second=None,
        to_second=None,
        cursor=None,
        limit=2,
        db=object(),
    )

    assert loader_calls == [
        ("get", (get_new, get_lookahead)),
        ("post", (post_id,)),
    ]
    assert [(item["kind"], item["id"]) for item in payload["items"]] == [
        ("get", str(get_new)),
        ("post", str(post_id)),
    ]
    assert payload["has_more"] is True
    post = payload["items"][1]
    assert post["request_content_type"] == "application/json"
    assert (
        post["request_body_digest"]
        == artifact_content_hash(artifact_content_key(b"{}")).hex()
    )
    assert post["request_body_size"] == 2


def test_archive_history_maps_invalid_or_foreign_capture_graphs_to_503(
    monkeypatch,
) -> None:
    url = "https://example.com/page"
    capture_id = pack_capture_id(1_003, 0, 1)
    get_url = _pure_url_row("get", url_id=11, path="/page")
    foreign = _pure_selection(
        "get",
        capture_id=capture_id,
        url_id=99,
        path="/page",
    )
    monkeypatch.setattr(archive_history, "get_url_rows", lambda _db, _url: (get_url,))
    monkeypatch.setattr(
        archive_queries,
        "post_urls_for_identity",
        lambda _db, _url: (),
    )
    monkeypatch.setattr(
        archive_queries,
        "history_capture_ids",
        lambda *_args, **_kwargs: [capture_id],
    )
    monkeypatch.setattr(
        archive_schemas,
        "capture_selections",
        lambda *_args, **_kwargs: [foreign],
    )

    with pytest.raises(HTTPException) as raised:
        archive_history.url_capture_history(
            url=url,
            capture_kind="get",
            http_status=None,
            from_second=None,
            to_second=None,
            cursor=None,
            limit=2,
            db=object(),
        )

    assert raised.value.status_code == 503
    assert raised.value.detail == CAPTURE_GRAPH_UNAVAILABLE


def test_archive_history_cursor_is_bound_to_url_and_filters(monkeypatch) -> None:
    url = "https://example.com/page"
    get_url = _pure_url_row("get", url_id=11, path="/page")
    cursor = encode_cursor(
        "archive-url-history",
        {"second": EPOCH_UNIX_SECOND + 1_003, "kind": 0, "id": 1},
        filters={
            "url": url,
            "capture_kind": "all",
            "http_status": None,
            "from_second": None,
            "to_second": None,
        },
    )
    monkeypatch.setattr(archive_history, "get_url_rows", lambda _db, _url: (get_url,))
    monkeypatch.setattr(
        archive_queries,
        "post_urls_for_identity",
        lambda _db, _url: (),
    )

    with pytest.raises(HTTPException) as raised:
        archive_history.url_capture_history(
            url=url,
            capture_kind="get",
            http_status=None,
            from_second=None,
            to_second=None,
            cursor=cursor,
            limit=2,
            db=object(),
        )

    assert raised.value.status_code == 400
    assert raised.value.detail["reason"] == "invalid_cursor"


def test_archive_history_rejects_incomplete_post_request_graph(
    monkeypatch,
) -> None:
    url = "https://example.com/page"
    capture_id = pack_capture_id(1_002, 0, 1)
    post_url = _pure_url_row("post", url_id=22, path="/page")
    monkeypatch.setattr(archive_history, "get_url_rows", lambda _db, _url: ())
    monkeypatch.setattr(
        archive_queries,
        "post_urls_for_identity",
        lambda _db, _url: (post_url,),
    )
    monkeypatch.setattr(
        archive_queries,
        "history_capture_ids",
        lambda *_args, **_kwargs: [capture_id],
    )
    def reject_incomplete(*_args, **_kwargs):
        raise archive_schemas.ReplayGraphError("POST request graph is incomplete")

    monkeypatch.setattr(archive_schemas, "capture_selections", reject_incomplete)

    with pytest.raises(HTTPException) as raised:
        archive_history.url_capture_history(
            url=url,
            capture_kind="post",
            http_status=None,
            from_second=None,
            to_second=None,
            cursor=None,
            limit=2,
            db=object(),
        )

    assert raised.value.status_code == 503


def test_archive_history_maps_invalid_persisted_capture_id_to_503(
    monkeypatch,
) -> None:
    url = "https://example.com/page"
    invalid_slot_id = pack_capture_id(1_003, 1, 1)
    get_url = _pure_url_row("get", url_id=11, path="/page")
    monkeypatch.setattr(archive_history, "get_url_rows", lambda _db, _url: (get_url,))
    monkeypatch.setattr(
        archive_queries,
        "post_urls_for_identity",
        lambda _db, _url: (),
    )
    monkeypatch.setattr(
        archive_queries,
        "history_capture_ids",
        lambda *_args, **_kwargs: [invalid_slot_id],
    )

    def reject_invalid_id(*_args, **_kwargs):
        raise ValueError("Capture uses an unsupported generator slot")

    monkeypatch.setattr(archive_schemas, "capture_selections", reject_invalid_id)

    with pytest.raises(HTTPException) as raised:
        archive_history.url_capture_history(
            url=url,
            capture_kind="get",
            http_status=None,
            from_second=None,
            to_second=None,
            cursor=None,
            limit=2,
            db=object(),
        )

    assert raised.value.status_code == 503


def test_archive_url_search_batch_verifies_all_bounded_candidates(
    monkeypatch,
) -> None:
    get_candidates = [
        archive_queries.UrlIdentityCandidate(
            kind="get",
            url_id=url_id,
            original_url=f"https://example.com/get-{url_id}",
            capture_id=pack_capture_id(2_000 + url_id, 0, 1),
        )
        for url_id in (1, 3)
    ]
    post_candidates = [
        archive_queries.UrlIdentityCandidate(
            kind="post",
            url_id=url_id,
            original_url=f"https://example.com/post-{url_id}",
            capture_id=pack_capture_id(2_000 + url_id, 0, 1),
        )
        for url_id in (2, 4)
    ]
    all_candidates = get_candidates + post_candidates
    selections = {
        (candidate.kind, candidate.capture_id): _pure_selection(
            candidate.kind,
            capture_id=candidate.capture_id,
            url_id=candidate.url_id,
            path=candidate.original_url.removeprefix("https://example.com"),
        )
        for candidate in all_candidates
    }
    loader_calls: list[tuple[str, tuple[int, ...]]] = []

    def candidates(_db, *, kind, **_kwargs):
        return get_candidates if kind == "get" else post_candidates

    def load(_db, *, capture_kind, capture_ids):
        ids = tuple(capture_ids)
        loader_calls.append((capture_kind, ids))
        return [selections[(capture_kind, capture_id)] for capture_id in ids]

    monkeypatch.setattr(archive_queries, "url_identity_candidates", candidates)
    monkeypatch.setattr(archive_schemas, "capture_selections", load)

    payload = archive_identities.search_url_identities(
        q="",
        capture_kind="all",
        http_status=None,
        from_second=None,
        to_second=None,
        cursor=None,
        limit=2,
        db=object(),
    )

    assert loader_calls == [
        ("get", tuple(item.capture_id for item in get_candidates)),
        ("post", tuple(item.capture_id for item in post_candidates)),
    ]
    assert [(item["kind"], item["id"]) for item in payload["items"]] == [
        ("get", 1),
        ("post", 2),
    ]
    assert payload["has_more"] is True


def test_archive_url_search_cursor_is_bound_to_normalized_filters() -> None:
    cursor = encode_cursor(
        "archive-url-identities",
        {"get": 7, "post": 9},
        filters={
            "search": "old query",
            "capture_kind": "all",
            "http_status": None,
            "from_second": None,
            "to_second": None,
        },
    )

    with pytest.raises(HTTPException) as raised:
        archive_identities.search_url_identities(
            q="new query",
            capture_kind="all",
            http_status=None,
            from_second=None,
            to_second=None,
            cursor=cursor,
            limit=2,
            db=object(),
        )

    assert raised.value.status_code == 400
    assert raised.value.detail["reason"] == "invalid_cursor"


def _search_all_urls(*, cursor: str | None, limit: int) -> dict[str, object]:
    return archive_identities.search_url_identities(
        q="",
        capture_kind="all",
        http_status=None,
        from_second=None,
        to_second=None,
        cursor=cursor,
        limit=limit,
        db=object(),
    )


def test_archive_url_search_pages_from_int32_minimum_and_keeps_idle_kind_open(
    monkeypatch,
) -> None:
    candidates = [
        archive_queries.UrlIdentityCandidate(
            kind=kind,
            url_id=url_id,
            original_url=f"https://example.com/{kind}{url_id}",
            capture_id=pack_capture_id(3_000 + index, 0, 1),
        )
        for index, (kind, url_id) in enumerate(
            (("get", SIGNED_INT32_MIN), ("get", 0), ("post", -1))
        )
    ]
    selections = {
        (item.kind, item.capture_id): _pure_selection(
            item.kind,
            capture_id=item.capture_id,
            url_id=item.url_id,
            path=item.original_url.removeprefix("https://example.com"),
        )
        for item in candidates
    }
    calls: list[tuple[str, int | None]] = []

    def load_candidates(_db, *, kind, after_id, limit, **_kwargs):
        calls.append((kind, after_id))
        return [
            item
            for item in candidates
            if item.kind == kind and (after_id is None or item.url_id > after_id)
        ][: limit + 1]

    monkeypatch.setattr(archive_queries, "url_identity_candidates", load_candidates)
    monkeypatch.setattr(
        archive_schemas,
        "capture_selections",
        lambda _db, *, capture_kind, capture_ids: [
            selections[(capture_kind, capture_id)] for capture_id in capture_ids
        ],
    )

    pages = [_search_all_urls(cursor=None, limit=1)]
    while pages[-1]["next_cursor"] is not None:
        pages.append(_search_all_urls(cursor=pages[-1]["next_cursor"], limit=1))

    assert [
        (item["kind"], item["id"]) for page in pages for item in page["items"]
    ] == [("get", SIGNED_INT32_MIN), ("post", -1), ("get", 0)]
    assert calls == [
        ("get", None),
        ("post", None),
        ("get", SIGNED_INT32_MIN),
        ("post", None),
        ("get", SIGNED_INT32_MIN),
        ("post", -1),
    ]
    assert decode_cursor(
        pages[0]["next_cursor"],
        "archive-url-identities",
        filters=URL_SEARCH_FILTERS,
    ) == {"get": SIGNED_INT32_MIN, "post": None}


@pytest.mark.parametrize(
    "position",
    [SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1, True, "1"],
)
def test_archive_url_search_cursor_rejects_non_int32_url_ids(position) -> None:
    cursor = encode_cursor(
        "archive-url-identities",
        {"get": None, "post": position},
        filters=URL_SEARCH_FILTERS,
    )

    with pytest.raises(HTTPException) as raised:
        _search_all_urls(cursor=cursor, limit=1)

    assert raised.value.status_code == 400
    assert raised.value.detail["reason"] == "invalid_cursor"


def test_archive_url_search_fails_closed_when_lookahead_graph_is_missing(
    monkeypatch,
) -> None:
    candidates = [
        archive_queries.UrlIdentityCandidate(
            kind="get",
            url_id=url_id,
            original_url=f"https://example.com/get-{url_id}",
            capture_id=pack_capture_id(2_000 + url_id, 0, 1),
        )
        for url_id in (1, 2)
    ]
    first = candidates[0]
    monkeypatch.setattr(
        archive_queries,
        "url_identity_candidates",
        lambda *_args, **_kwargs: candidates,
    )
    monkeypatch.setattr(
        archive_schemas,
        "capture_selections",
        lambda *_args, **_kwargs: [
            _pure_selection(
                "get",
                capture_id=first.capture_id,
                url_id=first.url_id,
                path=first.original_url.removeprefix("https://example.com"),
            )
        ],
    )

    with pytest.raises(HTTPException) as raised:
        archive_identities.search_url_identities(
            q="",
            capture_kind="get",
            http_status=None,
            from_second=None,
            to_second=None,
            cursor=None,
            limit=1,
            db=object(),
        )

    assert raised.value.status_code == 503


def _post_candidate_sql(after_id: int | None) -> str:
    statement = archive_queries.url_identity_candidate_statement(
        kind="post",
        url_model=PostUrl,
        capture_model=PostCapture,
        after_id=after_id,
        search="",
        http_status=202,
        from_second=None,
        to_second=None,
        limit=12,
    )
    return str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


def test_archive_url_candidate_query_uses_one_bounded_lateral_index_probe() -> None:
    sql = _post_candidate_sql(7)

    assert "JOIN LATERAL" in sql
    assert "post_captures.url_id = post_urls.id" in sql
    assert "post_captures.http_status = 202" in sql
    assert "ORDER BY post_captures.id DESC" in sql
    assert "LIMIT 1" in sql
    assert sql.rstrip().endswith("LIMIT 13")


def test_archive_url_candidate_query_bounds_only_an_advanced_cursor() -> None:
    assert "post_urls.id >" not in _post_candidate_sql(None)
    assert f"post_urls.id > {SIGNED_INT32_MIN}" in _post_candidate_sql(SIGNED_INT32_MIN)
