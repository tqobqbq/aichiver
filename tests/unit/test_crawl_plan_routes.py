from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from webarchiver.api.app import create_app
from webarchiver.db.models import ApexDomain, Base, CrawlPlan, SiteAiPackage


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
    db.add(SiteAiPackage(id=0, status="active"))
    apex = ApexDomain(apex_hostname="plans.example", site_ai_package_id=0)
    db.add(apex)
    db.commit()
    from webarchiver.api.deps import db_session

    app = create_app()
    app.dependency_overrides[db_session] = lambda: db
    return TestClient(app), db, int(apex.id)


def test_crawl_plan_list_uses_id_cursor_and_unix_seconds() -> None:
    client, db, apex_id = _client_and_session()
    when = datetime(2026, 7, 29, 12, 30, tzinfo=timezone.utc)
    try:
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
    finally:
        db.close()


def test_crawl_plan_pause_resume_and_validation() -> None:
    client, db, apex_id = _client_and_session()
    try:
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
    finally:
        db.close()
