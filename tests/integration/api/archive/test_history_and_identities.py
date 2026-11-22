from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.artifact_identity import artifact_content_hash, artifact_content_key
from aichiver.artifact_locator import pack_artifact_id
from aichiver.capture_identity import pack_capture_id
from aichiver.db.models import (
    Artifact, ArtifactFile, ApexDomain, ContentTypeCode, FullDomain,
    GetCapture, GetUrl, PostCapture, PostUrl, SiteAiPackage,
)
from aichiver.integer_limits import SIGNED_INT16_MIN, SIGNED_INT32_MIN
from aichiver.time import PROJECT_EPOCH_UNIX_SECOND, PROJECT_SECOND_MAX
from aichiver.url_identity import path_digest


GET_1_ID = pack_capture_id(1_000, 0, 100)
POST_1_ID = pack_capture_id(1_001, 0, 100)
GET_2_SECOND = 2_097_152
GET_2_ID = pack_capture_id(GET_2_SECOND, 0, 1)
ARTIFACT_ID = pack_artifact_id(1, 0)
URL = "https://example.com/page?x=1"


@pytest.fixture()
def client_and_session(postgres_database_engine: Engine):
    session_factory = sessionmaker(bind=postgres_database_engine, expire_on_commit=False)
    with session_factory() as db:
        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        with TestClient(app) as client:
            yield client, db


def _seed_history(db) -> None:
    db.add(SiteAiPackage(id=0))
    db.flush()
    db.add_all([
        ApexDomain(id=1, apex_hostname="example.com"),
        ContentTypeCode(id=1, name="text/html"),
        ContentTypeCode(id=2, name="application/json"),
        ArtifactFile(id=1, written_bytes=1024),
    ])
    db.flush()
    db.add_all([
        FullDomain(id=1, apex_domain_id=1, subdomain=None),
        Artifact(id=ARTIFACT_ID, content_key=artifact_content_key(b"{}")),
    ])
    db.flush()
    db.add_all([
        GetUrl(id=1, full_domain_id=1, is_https=True, path_digest=path_digest("/page?x=1"), path="/page?x=1"),
        GetUrl(id=2, full_domain_id=1, is_https=True, path_digest=path_digest("/uncaptured"), path="/uncaptured"),
        PostUrl(id=1, full_domain_id=1, is_https=True, path_digest=path_digest("/page?x=1"), path="/page?x=1", request_content_type_code=2),
    ])
    db.flush()
    db.add_all([
        GetCapture(id=GET_1_ID, url_id=1, artifact_id=ARTIFACT_ID, content_type_code=1, http_status=200),
        GetCapture(id=GET_2_ID, url_id=1, artifact_id=ARTIFACT_ID, content_type_code=1, http_status=201),
        PostCapture(id=POST_1_ID, url_id=1, request_artifact_id=ARTIFACT_ID, response_artifact_id=ARTIFACT_ID, content_type_code=1, http_status=202),
    ])
    db.commit()


def _seed_extra_get(db, *, path: str, subdomain: str | None = None):
    domain_id = 1
    if subdomain is not None:
        domain_id = 2
        db.add(FullDomain(id=domain_id, apex_domain_id=1, subdomain=subdomain))
        db.flush()
    db.add(GetUrl(id=3, full_domain_id=domain_id, is_https=True, path_digest=path_digest(path), path=path))
    db.flush()
    db.add(GetCapture(id=pack_capture_id(2_000, 0, 1), url_id=3, artifact_id=ARTIFACT_ID, content_type_code=1, http_status=200))
    db.commit()


def test_record_lists_page_descending_and_search_exact_identities(client_and_session):
    from aichiver.db.models import GetUrlState, SiteAiAuthoringPolicy

    client, db = client_and_session
    _seed_history(db)
    _seed_extra_get(db, path="/more", subdomain="www")
    db.add(SiteAiAuthoringPolicy(id=1, success_weight=5, failure_weight=1, thresholds=[50], global_notes_auto=True))
    db.add(ApexDomain(id=2, apex_hostname="other.example"))
    db.add_all(GetUrlState(url_id=identity) for identity in (1, 2, 3))
    db.commit()

    for endpoint, ids in (("/api/domains", [2, 1]), ("/api/domains/full", [2, 1]),
                          ("/api/frontier/page", [3, 2, 1])):
        first = client.get(endpoint, params={"limit": 1})
        assert first.status_code == 200, first.text
        assert [row["id"] for row in first.json()["items"]] == ids[:1]
        jumped = client.get(endpoint, params={"limit": 1, "offset": 1}).json()
        assert [row["id"] for row in jumped["items"]] == ids[1:2]

    full = client.get("/api/domains/full", params={"q": "WWW.EXAMPLE.COM"}).json()
    assert [(row["id"], row["hostname"], row["apex_domain_id"]) for row in full["items"]] == [(2, "www.example.com", 1)]
    assert client.get("/api/domains", params={"q": "example", "match": "exact"}).json()["items"] == []
    assert len(client.get("/api/domains", params={"q": "example", "match": "contains"}).json()["items"]) == 2
    urls = client.get("/api/frontier/page", params={"q": "HTTPS://EXAMPLE.COM/page?x=1#ignored"}).json()
    assert [row["id"] for row in urls["items"]] == [1]
    assert urls["items"][0]["full_domain_id"] == 1
    assert client.get("/api/frontier/page", params={"q": "example.com/missing"}).json()["items"] == []


def test_global_captures_merge_streams_search_and_jump_without_losing_precision(client_and_session):
    client, db = client_and_session
    _seed_history(db)
    first = client.get("/api/archive/captures", params={"limit": 1})
    assert first.status_code == 200, first.text
    assert first.json()["items"][0]["id"] == str(GET_2_ID)
    assert first.json()["items"][0]["url"] == URL
    cursor = first.json()["next_cursor"]
    second = client.get("/api/archive/captures", params={"limit": 1, "cursor": cursor}).json()
    jumped = client.get("/api/archive/captures", params={"limit": 1, "offset": 1}).json()
    assert second["items"] == jumped["items"]
    assert second["items"][0]["id"] == str(POST_1_ID)
    final = client.get("/api/archive/captures", params={"limit": 1, "cursor": second["next_cursor"]}).json()
    assert [row["id"] for row in final["items"]] == [str(GET_1_ID)]
    assert final["has_more"] is False
    after_jump = client.get("/api/archive/captures", params={"limit": 1, "cursor": jumped["next_cursor"]}).json()
    assert after_jump["items"] == final["items"]
    assert after_jump["has_more"] is False
    exact = client.get("/api/archive/captures", params={"q": str(GET_2_ID)}).json()
    assert [row["id"] for row in exact["items"]] == [str(GET_2_ID)]
    filtered = client.get("/api/archive/captures", params={"capture_kind": "post", "url_id": 1, "q": URL}).json()
    assert [row["id"] for row in filtered["items"]] == [str(POST_1_ID)]
    assert client.get("/api/archive/captures", params={"cursor": cursor, "q": URL}).status_code == 400
    assert client.get("/api/archive/captures", params={"offset": -1}).status_code == 422
    assert client.get("/api/archive/captures", params={"offset": 100}).json()["items"] == []


def test_archive_url_jump_matches_cursor_page(client_and_session):
    client, db = client_and_session
    _seed_history(db)
    _seed_extra_get(db, path="/newest")
    db.add(PostUrl(id=4, full_domain_id=1, is_https=True, path_digest=path_digest("/post"), path="/post", request_content_type_code=2))
    db.flush()
    db.add(PostCapture(id=pack_capture_id(2_001, 0, 1), url_id=4, request_artifact_id=ARTIFACT_ID, response_artifact_id=ARTIFACT_ID, content_type_code=1, http_status=200))
    db.commit()
    first = client.get("/api/archive/urls", params={"limit": 1}).json()
    assert [row["id"] for row in first["items"]] == [4]
    next_page = client.get("/api/archive/urls", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    jump = client.get("/api/archive/urls", params={"limit": 1, "offset": 1}).json()
    assert next_page["items"] == jump["items"]
    assert [row["kind"] for row in jump["items"]] == ["get"]
    after_jump = client.get("/api/archive/urls", params={"limit": 1, "cursor": jump["next_cursor"]}).json()
    next_offset = client.get("/api/archive/urls", params={"limit": 1, "offset": 2}).json()
    assert after_jump["items"] == next_offset["items"]
    assert [(row["kind"], row["id"]) for row in after_jump["items"]] == [("get", 1)]


def test_exact_searches_can_use_existing_identity_indexes(client_and_session):
    from sqlalchemy import select, text
    from aichiver.db.list_search import url_search

    _client, db = client_and_session
    _seed_history(db)
    # Small fixtures naturally favor sequential scans. Check index availability,
    # not the planner's cost preference for this three-row test database.
    db.execute(text("SET LOCAL enable_seqscan = off"))
    statement = select(GetUrl.id).join(FullDomain, FullDomain.id == GetUrl.full_domain_id).join(
        ApexDomain, ApexDomain.id == FullDomain.apex_domain_id,
    ).where(url_search(GetUrl, URL, "exact"))
    compiled = statement.compile(dialect=db.get_bind().dialect)
    plan = db.connection().exec_driver_sql("EXPLAIN (FORMAT JSON) " + str(compiled), compiled.params).scalar_one()

    def indexes(node):
        return {node["Index Name"]} if "Index Name" in node else set().union(*(indexes(child) for child in node.get("Plans", [])))

    assert {"uq_apex_domain_host", "uq_full_domains_apex_subdomain", "uq_get_urls_identity"} <= indexes(plan[0]["Plan"])


def test_archive_url_search_only_returns_identities_with_captures(client_and_session):
    client, db = client_and_session
    _seed_history(db)
    response = client.get("/api/archive/urls", params={"q": "example.com"})
    assert response.status_code == 200
    payload = response.json()
    assert [(item["kind"], item["id"]) for item in payload["items"]] == [("get", 1), ("post", 1)]
    assert all("uncaptured" not in item["url"] for item in payload["items"])
    assert payload["items"][1]["request_content_type"] == "application/json"
    assert "request_content_type_code" not in payload["items"][1]


@pytest.mark.parametrize("query,expected", [
    (URL, [("get", 1), ("post", 1)]),
    ("HTTPS://EXAMPLE.COM:443/page?x=1#fragment", [("get", 1), ("post", 1)]),
    ("example.com/page?x=1", [("get", 1), ("post", 1)]),
    ("https://example.com/page?x=2", []),
    ("http://example.com/page?x=1", []),
    ("https://example.com/uncaptured", []),
    ("https://example.com/missing", []),
])
def test_archive_search_matches_canonical_urls_or_host_path_substrings(client_and_session, query, expected):
    client, db = client_and_session
    _seed_history(db)
    response = client.get("/api/archive/urls", params={"q": query, "match": "contains" if "://" not in query and "/" in query else "exact"})
    assert response.status_code == 200
    assert [(item["kind"], item["id"]) for item in response.json()["items"]] == expected


def test_exact_url_search_does_not_match_another_urls_query_string(client_and_session):
    client, db = client_and_session
    _seed_history(db)
    _seed_extra_get(db, path=f"/redirect?to={URL}")
    response = client.get("/api/archive/urls", params={"q": URL})
    assert response.status_code == 200
    assert [(item["kind"], item["id"]) for item in response.json()["items"]] == [("get", 1), ("post", 1)]


@pytest.mark.parametrize("query", ["www.example.com", "www.example.com/page", "HTTPS://WWW.EXAMPLE.COM/page?x=1"])
def test_archive_search_matches_complete_subdomain_hostnames(client_and_session, query):
    client, db = client_and_session
    _seed_history(db)
    _seed_extra_get(db, path="/page?x=1", subdomain="www")
    response = client.get("/api/archive/urls", params={"q": query, "match": "contains" if "://" not in query and "/" in query else "exact"})
    assert response.status_code == 200
    assert [(item["kind"], item["id"]) for item in response.json()["items"]] == [("get", 3)]


@pytest.mark.parametrize("query", ["%25", "_", "%25_"])
def test_archive_substring_search_escapes_like_wildcards(client_and_session, query):
    client, db = client_and_session
    _seed_history(db)
    _seed_extra_get(db, path="/literal%25_value")
    response = client.get("/api/archive/urls", params={"q": query, "match": "contains"})
    assert response.status_code == 200
    assert [(item["kind"], item["id"]) for item in response.json()["items"]] == [("get", 3)]


def test_archive_url_search_pages_url_ids_from_int32_minimum(client_and_session):
    client, db = client_and_session
    html, json_code = SIGNED_INT16_MIN, SIGNED_INT16_MIN + 1
    db.add(SiteAiPackage(id=0))
    db.flush()
    db.add_all([
        ApexDomain(id=SIGNED_INT32_MIN, apex_hostname="example.com"),
        ContentTypeCode(id=html, name="text/html"),
        ContentTypeCode(id=json_code, name="application/json"),
        ArtifactFile(id=1, written_bytes=1024),
    ])
    db.flush()
    db.add_all([
        FullDomain(id=SIGNED_INT32_MIN, apex_domain_id=SIGNED_INT32_MIN, subdomain=None),
        Artifact(id=ARTIFACT_ID, content_key=artifact_content_key(b"{}")),
    ])
    db.flush()
    identities = (("get", SIGNED_INT32_MIN), ("post", -1), ("get", 0))
    for kind, url_id in identities:
        path = f"/{kind}{url_id}"
        common = {"id": url_id, "full_domain_id": SIGNED_INT32_MIN, "is_https": True, "path_digest": path_digest(path), "path": path}
        db.add(GetUrl(**common) if kind == "get" else PostUrl(**common, request_content_type_code=json_code))
    db.flush()
    for index, (kind, url_id) in enumerate(identities):
        capture = {"id": pack_capture_id(1_000 + index, 0, 1), "url_id": url_id, "content_type_code": html, "http_status": 200}
        db.add(GetCapture(**capture, artifact_id=ARTIFACT_ID) if kind == "get" else PostCapture(
            **capture, request_artifact_id=ARTIFACT_ID, response_artifact_id=ARTIFACT_ID,
        ))
    db.commit()

    pages = [client.get("/api/archive/urls", params={"limit": 1}).json()]
    while pages[-1]["next_cursor"] is not None:
        pages.append(client.get("/api/archive/urls", params={"limit": 1, "cursor": pages[-1]["next_cursor"]}).json())
    items = [item for page in pages for item in page["items"]]
    assert [(item["kind"], item["id"], item["url"]) for item in items] == [
        ("get", 0, "https://example.com/get0"), ("post", -1, "https://example.com/post-1"),
        ("get", SIGNED_INT32_MIN, f"https://example.com/get{SIGNED_INT32_MIN}"),
    ]
    assert items[1]["request_content_type"] == "application/json"
    history = client.get("/api/archive/captures", params={"capture_kind": "get", "url_id": SIGNED_INT32_MIN})
    assert history.status_code == 200
    assert [item["url_id"] for item in history.json()["items"]] == [SIGNED_INT32_MIN]


def test_archive_get_history_pages_only_one_identity_without_hidden_cutoffs(client_and_session):
    client, db = client_and_session
    _seed_history(db)
    params = {"capture_kind": "get", "url_id": 1, "limit": 1}
    first_response = client.get("/api/archive/captures", params=params)
    assert first_response.status_code == 200
    first = first_response.json()
    second_response = client.get("/api/archive/captures", params={**params, "cursor": first["next_cursor"]})
    assert second_response.status_code == 200
    second = second_response.json()
    assert [(item["kind"], item["id"]) for item in first["items"]] == [("get", str(GET_2_ID))]
    assert [(item["kind"], item["id"]) for item in second["items"]] == [("get", str(GET_1_ID))]
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert second["next_cursor"] is None
    assert GET_2_ID == 9_007_199_254_740_993
    assert first["items"][0]["url"] == URL
    assert first["items"][0]["finished_at"] == PROJECT_EPOCH_UNIX_SECOND + GET_2_SECOND
    assert first["items"][0]["duration_seconds"] == 0.01
    assert first["items"][0]["started_at"] == PROJECT_EPOCH_UNIX_SECOND + GET_2_SECOND - 1
    assert "identities" not in first
    assert all({"status", "artifact_available", "replay_url"}.isdisjoint(item) for item in first["items"] + second["items"])


def test_archive_post_history_separates_content_types_but_keeps_all_request_bodies(client_and_session):
    client, db = client_and_session
    _seed_history(db)
    second_request = pack_artifact_id(1, 64)
    db.add_all([
        ContentTypeCode(id=3, name="text/plain"),
        Artifact(id=second_request, content_key=artifact_content_key(b'{"page":2}')),
    ])
    db.flush()
    db.add(PostUrl(id=2, full_domain_id=1, is_https=True, path_digest=path_digest("/page?x=1"), path="/page?x=1", request_content_type_code=3))
    db.flush()
    json_new = pack_capture_id(1_002, 0, 25)
    text_new = pack_capture_id(1_003, 0, 25)
    db.add_all([
        PostCapture(id=json_new, url_id=1, request_artifact_id=second_request, response_artifact_id=ARTIFACT_ID, content_type_code=1, http_status=200),
        PostCapture(id=text_new, url_id=2, request_artifact_id=ARTIFACT_ID, response_artifact_id=ARTIFACT_ID, content_type_code=1, http_status=200),
    ])
    db.commit()
    identities = client.get("/api/archive/urls", params={"q": URL}).json()["items"]
    assert [(item["kind"], item["id"], item.get("request_content_type")) for item in identities] == [
        ("post", 2, "text/plain"), ("get", 1, None), ("post", 1, "application/json"),
    ]
    params = {"capture_kind": "post", "url_id": 1, "limit": 1}
    first = client.get("/api/archive/captures", params=params).json()
    second = client.get("/api/archive/captures", params={**params, "cursor": first["next_cursor"]}).json()
    assert [item["id"] for page in (first, second) for item in page["items"]] == [str(json_new), str(POST_1_ID)]
    assert {item["request_content_type"] for page in (first, second) for item in page["items"]} == {"application/json"}
    assert second["has_more"] is False
    assert second["items"][0]["request_body_digest"] == artifact_content_hash(artifact_content_key(b"{}")).hex()
    assert first["items"][0]["request_body_digest"] != second["items"][0]["request_body_digest"]
    text = client.get("/api/archive/captures", params={"capture_kind": "post", "url_id": 2}).json()
    assert [item["id"] for item in text["items"]] == [str(text_new)]
    assert text["items"][0]["request_content_type"] == "text/plain"


def test_archive_search_filters_select_identities_not_their_history(client_and_session):
    client, db = client_and_session
    _seed_history(db)
    filtered = client.get("/api/archive/urls", params={
        "q": URL, "http_status": 201,
        "from_second": PROJECT_EPOCH_UNIX_SECOND + GET_2_SECOND,
        "to_second": PROJECT_EPOCH_UNIX_SECOND + GET_2_SECOND,
    }).json()
    assert [(item["kind"], item["id"]) for item in filtered["items"]] == [("get", 1)]
    history = client.get("/api/archive/captures", params={"capture_kind": "get", "url_id": 1}).json()
    assert [item["id"] for item in history["items"]] == [str(GET_2_ID), str(GET_1_ID)]


def test_archive_history_validates_cursor_scope_kind_and_identity(client_and_session):
    client, db = client_and_session
    _seed_history(db)
    params = {"capture_kind": "get", "url_id": 1, "limit": 1}
    cursor = client.get("/api/archive/captures", params=params).json()["next_cursor"]
    for changed in ({"capture_kind": "post"}, {"url_id": 2}, {"cursor": "not-base64"}):
        response = client.get("/api/archive/captures", params={**params, "cursor": cursor, **changed})
        assert response.status_code == 400
        assert response.json()["detail"]["reason"] == "invalid_cursor"
    identity_cursor = client.get("/api/archive/urls", params={"limit": 1}).json()["next_cursor"]
    response = client.get("/api/archive/captures", params={**params, "cursor": identity_cursor})
    assert response.status_code == 400
    assert response.json()["detail"]["reason"] == "invalid_cursor"


@pytest.mark.parametrize("url_id", [2, 404])
def test_archive_history_for_unknown_or_uncaptured_identity_is_empty(client_and_session, url_id):
    client, db = client_and_session
    _seed_history(db)
    response = client.get("/api/archive/captures", params={"capture_kind": "get", "url_id": url_id})
    assert response.status_code == 200
    assert response.json() == {"items": [], "has_more": False, "next_cursor": None}


@pytest.mark.parametrize("params", [{"capture_kind": "invalid"}, {"http_status": 600}, {"capture_kind": "get", "url_id": 1 << 31}])
def test_capture_list_rejects_invalid_filters(client_and_session, params):
    client, _db = client_and_session
    assert client.get("/api/archive/captures", params=params).status_code == 422


@pytest.mark.parametrize("endpoint,params", [
    ("/api/archive/captures", {"capture_kind": "get", "url_id": 1}),
    ("/api/archive/urls", {"q": "example.com"}),
])
def test_corrupt_next_page_does_not_block_the_displayed_page(client_and_session, endpoint, params):
    client, db = client_and_session
    _seed_history(db)
    if endpoint.endswith("captures"):
        db.get(GetCapture, GET_1_ID).artifact_id = pack_artifact_id(9, 0)
    else:
        db.get(PostCapture, POST_1_ID).request_artifact_id = pack_artifact_id(9, 0)
    db.commit()
    first = client.get(endpoint, params={**params, "limit": 1})
    assert first.status_code == 200
    page = first.json()
    assert [item["kind"] for item in page["items"]] == ["get"]
    assert page["has_more"] is True
    next_page = client.get(endpoint, params={**params, "limit": 1, "cursor": page["next_cursor"]})
    assert next_page.status_code == 503
    assert next_page.json()["detail"] == "archive capture graph unavailable"


@pytest.mark.parametrize("project_second", [0, 1_001, PROJECT_SECOND_MAX])
@pytest.mark.parametrize("kind,model", [("get", GetCapture), ("post", PostCapture)])
def test_history_cursor_uses_descending_capture_id_within_one_second(client_and_session, project_second, kind, model):
    client, db = client_and_session
    _seed_history(db)
    db.query(model).delete()
    expected = []
    for duration in (100, 99, 1):
        capture_id = pack_capture_id(project_second, 0, duration)
        artifacts = {"artifact_id": ARTIFACT_ID} if kind == "get" else {"request_artifact_id": ARTIFACT_ID, "response_artifact_id": ARTIFACT_ID}
        db.add(model(id=capture_id, url_id=1, http_status=200, content_type_code=1, **artifacts))
        expected.append(str(capture_id))
    db.commit()

    actual = []
    params = {"capture_kind": kind, "url_id": 1, "limit": 1}
    for index in range(len(expected)):
        response = client.get("/api/archive/captures", params=params)
        assert response.status_code == 200
        page = response.json()
        actual.extend(item["id"] for item in page["items"])
        assert {item["kind"] for item in page["items"]} == {kind}
        assert page["has_more"] is (index < len(expected) - 1)
        params["cursor"] = page["next_cursor"]
    assert actual == expected
    assert page["next_cursor"] is None
