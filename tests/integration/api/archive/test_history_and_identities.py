from __future__ import annotations

import pytest

from fastapi.testclient import TestClient

from sqlalchemy import Engine

from sqlalchemy.orm import sessionmaker

from aichiver.artifact_identity import artifact_content_hash, artifact_content_key

from aichiver.artifact_locator import pack_artifact_id

from aichiver.api.app import create_app

from aichiver.capture_identity import pack_capture_id

from aichiver.db.models import (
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

from aichiver.integer_limits import SIGNED_INT16_MIN, SIGNED_INT32_MIN

from aichiver.time import PROJECT_EPOCH_UTC, unix_seconds
from aichiver.url_identity import path_digest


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
    from aichiver.api.deps import db_session

    with session_factory() as db:
        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        with TestClient(app) as client:
            yield client, db


def _seed_history(db) -> None:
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


def test_archive_url_search_pages_url_ids_from_int32_minimum(
    client_and_session,
) -> None:
    client, db = client_and_session
    html, json_code = SIGNED_INT16_MIN, SIGNED_INT16_MIN + 1
    db.add(SiteAiPackage(id=0, is_active=True))
    db.flush()
    db.add_all(
        [
            ApexDomain(id=SIGNED_INT32_MIN, apex_hostname="example.com"),
            ContentTypeCode(id=html, name="text/html"),
            ContentTypeCode(id=json_code, name="application/json"),
            ArtifactFile(id=1, written_bytes=1024),
        ]
    )
    db.flush()
    db.add_all(
        [
            FullDomain(
                id=SIGNED_INT32_MIN,
                apex_domain_id=SIGNED_INT32_MIN,
                subdomain=None,
            ),
            Artifact(id=ARTIFACT_ID, content_key=artifact_content_key(b"{}")),
        ]
    )
    db.flush()
    identities = (("get", SIGNED_INT32_MIN), ("post", -1), ("get", 0))
    for kind, url_id in identities:
        path = f"/{kind}{url_id}"
        common = {
            "id": url_id,
            "full_domain_id": SIGNED_INT32_MIN,
            "is_https": True,
            "path_digest": path_digest(path),
            "path": path,
        }
        db.add(
            GetUrl(**common)
            if kind == "get"
            else PostUrl(**common, request_content_type_code=json_code)
        )
    db.flush()
    for index, (kind, url_id) in enumerate(identities):
        capture = {
            "id": pack_capture_id(1_000 + index, 0, 1),
            "url_id": url_id,
            "content_type_code": html,
            "http_status": 200,
        }
        db.add(
            GetCapture(**capture, artifact_id=ARTIFACT_ID)
            if kind == "get"
            else PostCapture(
                **capture,
                request_artifact_id=ARTIFACT_ID,
                response_artifact_id=ARTIFACT_ID,
            )
        )
    db.commit()

    pages = [client.get("/api/archive/urls", params={"limit": 1}).json()]
    while pages[-1]["next_cursor"] is not None:
        pages.append(
            client.get(
                "/api/archive/urls",
                params={"limit": 1, "cursor": pages[-1]["next_cursor"]},
            ).json()
        )

    items = [item for page in pages for item in page["items"]]
    assert [(item["kind"], item["id"], item["url"]) for item in items] == [
        ("get", SIGNED_INT32_MIN, f"https://example.com/get{SIGNED_INT32_MIN}"),
        ("post", -1, "https://example.com/post-1"),
        ("get", 0, "https://example.com/get0"),
    ]
    assert items[1]["request_content_type_code"] == json_code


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
    assert [(item["kind"], item["id"]) for item in second["items"]] == [
        ("get", str(GET_1_ID))
    ]
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert GET_2_ID == 9_007_199_254_740_993
    assert first["items"][0]["finished_at"] == EPOCH_UNIX_SECOND + GET_2_SECOND
    assert first["items"][0]["replay_url"] == (
        f"http://localhost:8000/render/{EPOCH_UNIX_SECOND + GET_2_SECOND}/https://example.com/page?x=1"
    )
    post = first["items"][1]
    assert post["request_content_type"] == "application/json"
    assert (
        post["request_body_digest"]
        == artifact_content_hash(artifact_content_key(b"{}")).hex()
    )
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

    assert [(item["kind"], item["id"]) for item in filtered["items"]] == [
        ("get", str(GET_2_ID))
    ]
    assert invalid.status_code == 400
    assert missing.status_code == 404


@pytest.mark.parametrize("endpoint, params", [
    ("/api/archive/history", {"url": "https://example.com/page?x=1"}),
    ("/api/archive/urls", {"q": "example.com"}),
])
def test_corrupt_next_page_does_not_block_the_displayed_page(client_and_session, endpoint, params):
    client, db = client_and_session
    _seed_history(db)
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
