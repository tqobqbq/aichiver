from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from webarchiver.artifact_identity import artifact_content_hash, artifact_content_key
from webarchiver.artifact_locator import pack_artifact_id
from webarchiver.api import routes_archive
from webarchiver.api.app import create_app
from webarchiver.capture_identity import pack_capture_id
from webarchiver.db.models import (
    Artifact,
    ArtifactFile,
    ApexDomain,
    ContentTypeCode,
    GetCapture,
    GetUrl,
    FullDomain,
    PostCapture,
    PostUrl,
    SiteAiPackage,
)
from webarchiver.replay.capture_lookup import ReplaySelection
from webarchiver.time import PROJECT_EPOCH_UTC, unix_seconds
from webarchiver.url_identity import path_digest


EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)
GET_1_ID = pack_capture_id(1_000, 0, 100)
POST_1_ID = pack_capture_id(1_001, 0, 100)
GET_2_SECOND = 2_097_152
GET_2_ID = pack_capture_id(GET_2_SECOND, 0, 1)
ARTIFACT_ID = pack_artifact_id(1, 0)


@pytest.fixture()
def client_and_session(postgres_database_engine: Engine):
    session_factory = sessionmaker(
        bind=postgres_database_engine,
        expire_on_commit=False,
    )
    from webarchiver.api.deps import db_session

    with session_factory() as db:
        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        with TestClient(app) as client:
            yield client, db


def _seed_history(db) -> None:
    url = "https://example.com/page?x=1"
    request_payload = b"{}"
    db.add(SiteAiPackage(id=0, is_active=True))
    db.flush()
    db.add_all(
        [
            ApexDomain(id=1, apex_hostname="example.com"),
            ContentTypeCode(id=1, name="text/html"),
            ContentTypeCode(id=2, name="application/json"),
            ArtifactFile(id=1, written_bytes=1024),
        ]
    )
    db.flush()
    db.add_all(
        [
            FullDomain(id=1, apex_domain_id=1, subdomain=None),
            Artifact(
                id=ARTIFACT_ID,
                content_key=artifact_content_key(request_payload),
            ),
        ]
    )
    db.flush()
    db.add_all(
        [
            GetUrl(
                id=1,
                full_domain_id=1,
                is_https=True,
                path_digest=path_digest("/page?x=1"),
                path="/page?x=1",
            ),
            GetUrl(
                id=2,
                full_domain_id=1,
                is_https=True,
                path_digest=path_digest("/uncaptured"),
                path="/uncaptured",
            ),
            PostUrl(
                id=1,
                full_domain_id=1,
                is_https=True,
                path_digest=path_digest("/page?x=1"),
                path="/page?x=1",
                request_content_type_code=2,
            ),
        ]
    )
    db.flush()
    db.add_all(
        [
            GetCapture(
                id=GET_1_ID,
                url_id=1,
                artifact_id=ARTIFACT_ID,
                content_type_code=1,
                http_status=200,
            ),
            GetCapture(
                id=GET_2_ID,
                url_id=1,
                artifact_id=ARTIFACT_ID,
                content_type_code=1,
                http_status=201,
            ),
            PostCapture(
                id=POST_1_ID,
                url_id=1,
                request_artifact_id=ARTIFACT_ID,
                response_artifact_id=ARTIFACT_ID,
                content_type_code=1,
                http_status=202,
            ),
        ]
    )
    db.commit()


def test_archive_url_search_only_returns_identities_with_captures(
    client_and_session,
) -> None:
    client, db = client_and_session
    _seed_history(db)

    payload = client.get("/api/archive/urls", params={"q": "example.com"}).json()

    assert [(item["kind"], item["id"]) for item in payload["items"]] == [
        ("get", 1),
        ("post", 1),
    ]
    assert all("uncaptured" not in item["url"] for item in payload["items"])


def test_archive_history_merges_get_post_and_pages_without_duplicates(
    client_and_session,
) -> None:
    client, db = client_and_session
    _seed_history(db)
    url = "https://example.com/page?x=1"

    first = client.get(
        "/api/archive/history",
        params={"url": url, "limit": 2},
    ).json()
    second = client.get(
        "/api/archive/history",
        params={"url": url, "limit": 2, "cursor": first["next_cursor"]},
    ).json()

    assert [(item["kind"], item["id"]) for item in first["items"]] == [
        ("get", str(GET_2_ID)),
        ("post", str(POST_1_ID)),
    ]
    assert [(item["kind"], item["id"]) for item in second["items"]] == [("get", str(GET_1_ID))]
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert GET_2_ID == 9_007_199_254_740_993
    assert first["items"][0]["finished_at"] == EPOCH_UNIX_SECOND + GET_2_SECOND
    assert first["items"][0]["replay_url"] == (
        f"http://localhost:8000/render/{EPOCH_UNIX_SECOND + GET_2_SECOND}/https://example.com/page?x=1"
    )
    post = first["items"][1]
    assert post["request_content_type"] == "application/json"
    assert post["request_body_digest"] == artifact_content_hash(
        artifact_content_key(b"{}")
    ).hex()
    assert first["identities"] == {"get_url_ids": [1], "post_url_ids": [1]}
    assert all(
        {"status", "artifact_available"}.isdisjoint(item)
        for item in first["items"] + second["items"]
    )


def test_archive_history_validates_cursor_and_filters(client_and_session) -> None:
    client, db = client_and_session
    _seed_history(db)
    url = "https://example.com/page?x=1"

    filtered = client.get(
        "/api/archive/history",
        params={"url": url, "capture_kind": "get", "http_status": 201},
    ).json()
    invalid = client.get(
        "/api/archive/history",
        params={"url": url, "cursor": "not-base64"},
    )
    missing = client.get(
        "/api/archive/history",
        params={"url": "https://missing.example/"},
    )

    assert [(item["kind"], item["id"]) for item in filtered["items"]] == [("get", str(GET_2_ID))]
    assert invalid.status_code == 400
    assert missing.status_code == 404


def _pure_url_row(kind: str, *, url_id: int, path: str):
    common = {
        "id": url_id,
        "full_domain_id": 1,
        "is_https": True,
        "path_digest": path_digest(path),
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
        id=pack_artifact_id(1, 1_000 + url_id),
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
                id=pack_artifact_id(1, 2_000 + url_id),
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
                else pack_artifact_id(1, 2_000 + url_id)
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

    monkeypatch.setattr(routes_archive, "get_url_rows", lambda _db, _url: (get_url,))
    monkeypatch.setattr(
        routes_archive,
        "_post_urls_for_identity",
        lambda _db, _url: (post_url,),
    )

    def capture_ids(_db, *, model, **_kwargs):
        return (
            [get_new, get_lookahead]
            if model is GetCapture
            else [post_id]
        )

    def load(_db, *, capture_kind, capture_ids):
        ids = tuple(capture_ids)
        loader_calls.append((capture_kind, ids))
        return [selections[capture_id] for capture_id in ids]

    monkeypatch.setattr(routes_archive, "_history_capture_ids", capture_ids)
    monkeypatch.setattr(routes_archive, "capture_selections", load)

    payload = routes_archive.url_capture_history(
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
    assert post["request_body_digest"] == artifact_content_hash(
        artifact_content_key(b"{}")
    ).hex()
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
    monkeypatch.setattr(routes_archive, "get_url_rows", lambda _db, _url: (get_url,))
    monkeypatch.setattr(
        routes_archive,
        "_post_urls_for_identity",
        lambda _db, _url: (),
    )
    monkeypatch.setattr(
        routes_archive,
        "_history_capture_ids",
        lambda *_args, **_kwargs: [capture_id],
    )
    monkeypatch.setattr(
        routes_archive,
        "capture_selections",
        lambda *_args, **_kwargs: [foreign],
    )

    with pytest.raises(HTTPException) as raised:
        routes_archive.url_capture_history(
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
    assert raised.value.detail == routes_archive._CAPTURE_GRAPH_UNAVAILABLE


def test_archive_history_rejects_incomplete_post_request_graph(
    monkeypatch,
) -> None:
    url = "https://example.com/page"
    capture_id = pack_capture_id(1_002, 0, 1)
    post_url = _pure_url_row("post", url_id=22, path="/page")
    incomplete = _pure_selection(
        "post",
        capture_id=capture_id,
        url_id=22,
        path="/page",
        request_graph=False,
    )
    monkeypatch.setattr(routes_archive, "get_url_rows", lambda _db, _url: ())
    monkeypatch.setattr(
        routes_archive,
        "_post_urls_for_identity",
        lambda _db, _url: (post_url,),
    )
    monkeypatch.setattr(
        routes_archive,
        "_history_capture_ids",
        lambda *_args, **_kwargs: [capture_id],
    )
    monkeypatch.setattr(
        routes_archive,
        "capture_selections",
        lambda *_args, **_kwargs: [incomplete],
    )

    with pytest.raises(HTTPException) as raised:
        routes_archive.url_capture_history(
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
    monkeypatch.setattr(routes_archive, "get_url_rows", lambda _db, _url: (get_url,))
    monkeypatch.setattr(
        routes_archive,
        "_post_urls_for_identity",
        lambda _db, _url: (),
    )
    monkeypatch.setattr(
        routes_archive,
        "_history_capture_ids",
        lambda *_args, **_kwargs: [invalid_slot_id],
    )

    def reject_invalid_id(*_args, **_kwargs):
        raise ValueError("Capture uses an unsupported generator slot")

    monkeypatch.setattr(routes_archive, "capture_selections", reject_invalid_id)

    with pytest.raises(HTTPException) as raised:
        routes_archive.url_capture_history(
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
        routes_archive._UrlIdentityCandidate(
            kind="get",
            url_id=url_id,
            original_url=f"https://example.com/get-{url_id}",
            capture_id=pack_capture_id(2_000 + url_id, 0, 1),
        )
        for url_id in (1, 3)
    ]
    post_candidates = [
        routes_archive._UrlIdentityCandidate(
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

    monkeypatch.setattr(routes_archive, "_url_identity_candidates", candidates)
    monkeypatch.setattr(routes_archive, "capture_selections", load)

    payload = routes_archive.search_url_identities(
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


def test_archive_url_search_fails_closed_when_lookahead_graph_is_missing(
    monkeypatch,
) -> None:
    candidates = [
        routes_archive._UrlIdentityCandidate(
            kind="get",
            url_id=url_id,
            original_url=f"https://example.com/get-{url_id}",
            capture_id=pack_capture_id(2_000 + url_id, 0, 1),
        )
        for url_id in (1, 2)
    ]
    first = candidates[0]
    monkeypatch.setattr(
        routes_archive,
        "_url_identity_candidates",
        lambda *_args, **_kwargs: candidates,
    )
    monkeypatch.setattr(
        routes_archive,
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
        routes_archive.search_url_identities(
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


def test_archive_url_candidate_query_uses_one_bounded_lateral_index_probe() -> None:
    statement = routes_archive._url_identity_candidate_statement(
        kind="post",
        url_model=PostUrl,
        capture_model=PostCapture,
        after_id=7,
        search="",
        http_status=202,
        from_second=None,
        to_second=None,
        limit=12,
    )

    sql = str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )

    assert "JOIN LATERAL" in sql
    assert "post_captures.url_id = post_urls.id" in sql
    assert "post_captures.http_status = 202" in sql
    assert "ORDER BY post_captures.id DESC" in sql
    assert "LIMIT 1" in sql
    assert sql.rstrip().endswith("LIMIT 13")
