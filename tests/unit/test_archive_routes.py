from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from webarchiver.artifact_identity import artifact_content_hash, artifact_content_key
from webarchiver.api.app import create_app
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
from webarchiver.storage.shared import path_digest


def _at(second: int) -> datetime:
    return datetime.fromtimestamp(second, tz=timezone.utc)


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
                id=1,
                file_id=1,
                offset=0,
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
                original_url=url,
            ),
            GetUrl(
                id=2,
                full_domain_id=1,
                is_https=True,
                path_digest=path_digest("/uncaptured"),
                path="/uncaptured",
                original_url="https://example.com/uncaptured",
            ),
            PostUrl(
                id=1,
                full_domain_id=1,
                is_https=True,
                path_digest=path_digest("/page?x=1"),
                path="/page?x=1",
                request_content_type_code=2,
                original_url=url,
            ),
        ]
    )
    db.flush()
    db.add_all(
        [
            GetCapture(
                id=1,
                url_id=1,
                artifact_id=1,
                content_type_code=1,
                http_status=200,
                started_at=_at(999),
                finished_at=_at(1_000),
            ),
            GetCapture(
                id=2,
                url_id=1,
                artifact_id=1,
                content_type_code=1,
                http_status=201,
                started_at=_at(1_001),
                finished_at=_at(1_002),
            ),
            PostCapture(
                id=3,
                url_id=1,
                request_artifact_id=1,
                response_artifact_id=1,
                content_type_code=1,
                http_status=202,
                started_at=_at(1_000),
                finished_at=_at(1_001),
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
        ("get", 2),
        ("post", 3),
    ]
    assert [(item["kind"], item["id"]) for item in second["items"]] == [("get", 1)]
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert first["items"][0]["finished_at"] == 1_002
    assert first["items"][0]["replay_url"] == (
        "http://localhost:8000/render/1002/https://example.com/page?x=1"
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

    assert [(item["kind"], item["id"]) for item in filtered["items"]] == [("get", 2)]
    assert invalid.status_code == 400
    assert missing.status_code == 404
