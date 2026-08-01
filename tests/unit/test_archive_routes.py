from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from webarchiver.api.app import create_app
from webarchiver.db.enums import CaptureStatus, ScriptStatus, TriggerType
from webarchiver.db.models import (
    Artifact,
    ArtifactFile,
    ApexDomain,
    Base,
    ContentTypeCode,
    CrawlerScript,
    GetCapture,
    GetUrl,
    FullDomain,
    PostCapture,
    PostUrl,
    RequestBody,
    SchemeCode,
)


def _at(second: int) -> datetime:
    return datetime.fromtimestamp(second, tz=timezone.utc)


def _client_and_session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    db = Session()
    from webarchiver.api.deps import db_session

    app = create_app()
    app.dependency_overrides[db_session] = lambda: db
    return TestClient(app), db


def _seed_history(db) -> None:
    url = "https://example.com/page?x=1"
    db.add_all(
        [
            ApexDomain(id=1, apex_hostname="example.com"),
            FullDomain(id=1, apex_domain_id=1, subdomain=None),
            SchemeCode(id=1, name="https"),
            ContentTypeCode(id=1, name="text/html"),
            ContentTypeCode(id=2, name="application/json"),
            CrawlerScript(
                id=1,
                script_path="scripts/domain/example.py",
                status=ScriptStatus.ACTIVE,
                is_active=True,
            ),
            ArtifactFile(id=1, written_bytes=1024),
            Artifact(
                id=1,
                file_id=1,
                offset=0,
                size_bytes=2,
                content_hash="request-digest",
            ),
            RequestBody(id=1, artifact_id=1, request_content_type_code=2),
            GetUrl(id=1, full_domain_id=1, scheme_code=1, path="/page?x=1", original_url=url),
            GetUrl(
                id=2,
                full_domain_id=1,
                scheme_code=1,
                path="/uncaptured",
                original_url="https://example.com/uncaptured",
            ),
            PostUrl(
                id=1,
                full_domain_id=1,
                scheme_code=1,
                path="/page?x=1",
                request_content_type_code=2,
                original_url=url,
            ),
            GetCapture(
                id=1,
                url_id=1,
                script_id=1,
                status=CaptureStatus.COMPLETED,
                trigger_type=TriggerType.SEED,
                http_status=200,
                final_url=url,
                finished_at=_at(1_000),
            ),
            GetCapture(
                id=2,
                url_id=1,
                script_id=1,
                status=CaptureStatus.COMPLETED,
                trigger_type=TriggerType.RECRAWL,
                http_status=201,
                final_url=url,
                finished_at=_at(1_002),
            ),
            PostCapture(
                id=3,
                url_id=1,
                script_id=1,
                request_body_id=1,
                status=CaptureStatus.COMPLETED,
                trigger_type=TriggerType.MANUAL,
                http_status=202,
                final_url=url,
                finished_at=_at(1_001),
            ),
        ]
    )
    db.commit()


def test_archive_url_search_only_returns_identities_with_captures() -> None:
    client, db = _client_and_session()
    try:
        _seed_history(db)

        payload = client.get("/api/archive/urls", params={"q": "example.com"}).json()

        assert [(item["kind"], item["id"]) for item in payload["items"]] == [
            ("get", 1),
            ("post", 1),
        ]
        assert all("uncaptured" not in item["url"] for item in payload["items"])
    finally:
        db.close()


def test_archive_history_merges_get_post_and_pages_without_duplicates() -> None:
    client, db = _client_and_session()
    try:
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
        assert post["request_body_digest"] == "request-digest"
        assert first["identities"] == {"get_url_ids": [1], "post_url_ids": [1]}
    finally:
        db.close()


def test_archive_history_validates_cursor_and_filters() -> None:
    client, db = _client_and_session()
    try:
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
    finally:
        db.close()
