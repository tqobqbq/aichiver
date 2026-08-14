from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from webarchiver.api.app import create_app
from webarchiver.db.models import ApexDomain, CrawlPlan, SiteAiPackage


@pytest.fixture()
def client_and_session(postgres_database_engine: Engine):
    session_factory = sessionmaker(
        bind=postgres_database_engine,
        expire_on_commit=False,
    )
    from webarchiver.api.deps import db_session

    with session_factory() as db:
        db.add(SiteAiPackage(id=0, is_active=True))
        db.flush()
        apex = ApexDomain(apex_hostname="plans.example", site_ai_package_id=0)
        db.add(apex)
        db.commit()
        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        with TestClient(app) as client:
            yield client, db, int(apex.id)


def test_crawl_plan_list_uses_id_cursor_and_unix_seconds(client_and_session) -> None:
    client, db, apex_id = client_and_session
    when = datetime(2026, 7, 29, 12, 30, tzinfo=timezone.utc)
    for identifier in range(1, 4):
        db.add(
            CrawlPlan(
                id=identifier,
                apex_domain_id=apex_id,
                entrypoint=f"plan.{identifier}",
                interval_seconds=60,
                status="active",
                next_run_at=when,
                consecutive_failures=0,
            )
        )
    db.commit()

    first = client.get("/api/crawl-plans", params={"limit": 2}).json()
    second = client.get(
        "/api/crawl-plans",
        params={"limit": 2, "after_id": first["next_cursor"]},
    ).json()

    assert [item["id"] for item in first["items"]] == [1, 2]
    assert first["items"][0]["apex_domain_id"] == apex_id
    assert first["items"][0]["entrypoint"] == "plan.1"
    assert first["items"][0]["next_run_at"] == int(when.timestamp())
    assert first["has_more"] is True
    assert [item["id"] for item in second["items"]] == [3]
    assert second["has_more"] is False


def test_crawl_plan_pause_resume_and_validation(client_and_session) -> None:
    client, db, apex_id = client_and_session
    db.add(
        CrawlPlan(
            id=1,
            apex_domain_id=apex_id,
            entrypoint="incremental",
            interval_seconds=60,
            status="active",
            next_run_at=datetime.now(timezone.utc),
            consecutive_failures=0,
        )
    )
    db.commit()

    paused = client.post("/api/crawl-plans/1/status", json={"status": "paused"})
    resumed = client.post("/api/crawl-plans/1/status", json={"status": "active"})
    invalid = client.post("/api/crawl-plans/1/status", json={"status": "done"})
    missing = client.post("/api/crawl-plans/999/status", json={"status": "paused"})

    assert paused.status_code == 200 and paused.json()["status"] == "paused"
    assert resumed.status_code == 200 and resumed.json()["status"] == "active"
    assert invalid.status_code == 400
    assert missing.status_code == 404
