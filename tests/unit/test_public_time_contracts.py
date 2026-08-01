from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from webarchiver.api.app import create_app
from webarchiver.api.deps import db_session
from webarchiver.application import topic_review
from webarchiver.db.enums import DdlMode, ScriptStatus, TopicTermStatus
from webarchiver.db.models import (
    ApexDomain,
    Base,
    CrawlerScript,
    ScriptTrial,
    SiteAiPackage,
    SiteAiRecordView,
    TopicTermCandidate,
)
from webarchiver.time import unix_seconds


@pytest.fixture
def client_db() -> tuple[TestClient, Session]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = session_factory()
    app = create_app()
    app.dependency_overrides[db_session] = lambda: db
    client = TestClient(app)
    yield client, db
    client.close()
    db.close()
    engine.dispose()


def test_mounted_script_summary_uses_unix_seconds_for_nested_trial(
    client_db: tuple[TestClient, Session],
    tmp_path,
) -> None:
    client, db = client_db
    reviewed_at = datetime(2026, 7, 30, 8, 9, 10, tzinfo=UTC)
    trial_created_at = datetime(2026, 7, 30, 8, 10, 11, tzinfo=UTC)
    script_path = tmp_path / "example.py"
    script_path.write_text("# operator-reviewed script\n", encoding="utf-8")
    db.add(
        CrawlerScript(
            id=7,
            script_path=str(script_path),
            status=ScriptStatus.VALIDATED,
            reviewed_at=reviewed_at,
            is_active=False,
        )
    )
    db.add(
        ScriptTrial(
            id=9,
            script_id=7,
            capture_kind="get",
            capture_id=11,
            ddl_mode=DdlMode.SIMULATE,
            success=True,
            self_validation_passed=True,
            validation_report_json={"status": "passed"},
            created_at=trial_created_at,
        )
    )
    db.commit()

    response = client.get("/api/scripts/7/summary")
    trials = client.get("/api/scripts/7/trials")
    dashboard = client.get(
        "/api/review-dashboard/7",
        params={"apex_domain_id": 1},
    )

    assert response.status_code == 200
    assert trials.status_code == 200
    assert dashboard.status_code == 200
    payload = response.json()
    assert payload["reviewed_at"] == unix_seconds(reviewed_at)
    assert payload["recent_trials"][0]["created_at"] == unix_seconds(trial_created_at)
    assert isinstance(payload["reviewed_at"], int)
    assert isinstance(payload["recent_trials"][0]["created_at"], int)
    assert trials.json()["recent_trials"][0]["created_at"] == unix_seconds(
        trial_created_at
    )
    dashboard_payload = dashboard.json()
    assert dashboard_payload["script"]["reviewed_at"] == unix_seconds(reviewed_at)
    assert dashboard_payload["trial_summary"]["recent_trials"][0][
        "created_at"
    ] == unix_seconds(trial_created_at)


def test_mounted_term_candidate_payload_uses_unix_seconds_in_review_evidence(
    client_db: tuple[TestClient, Session],
    monkeypatch,
) -> None:
    client, db = client_db
    reviewed_at = datetime(2026, 7, 30, 9, 10, 11, tzinfo=UTC)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return reviewed_at if tz is not None else reviewed_at.replace(tzinfo=None)

    monkeypatch.setattr(topic_review, "datetime", FrozenDateTime)
    db.add(
        TopicTermCandidate(
            id=13,
            term="archival",
            status=TopicTermStatus.PENDING,
            evidence_json={"source": "term-miner"},
        )
    )
    db.commit()

    decision = client.post(
        "/api/topic-review/term-candidates/13/decision",
        json={"status": "approved", "reviewer": "operator"},
    )
    response = client.get("/api/topic-review/term-candidates")

    assert decision.status_code == 200
    assert response.status_code == 200
    evidence = response.json()["items"][0]["evidence"]
    expected_review = {
        "status": "approved",
        "reviewer": "operator",
        "reviewed_at": unix_seconds(reviewed_at),
    }
    assert evidence["last_review"] == expected_review
    assert evidence["reviews"] == [expected_review]
    assert isinstance(evidence["last_review"]["reviewed_at"], int)


def test_mounted_site_ai_and_table_payloads_keep_nested_system_times_as_seconds(
    client_db: tuple[TestClient, Session],
    monkeypatch,
    tmp_path,
) -> None:
    client, db = client_db
    base = unix_seconds(datetime(2026, 7, 30, 10, 0, tzinfo=UTC))
    assert isinstance(base, int)
    package_path = tmp_path / "site-package"
    package_path.mkdir()
    apex = ApexDomain(
        id=31,
        apex_hostname="example.com",
        notes_json={
            "site_ai_generation": {
                "started_at": base,
                "finished_at": base + 3,
            },
            "site_ai_generation_lease": {
                "started_at": base,
                "expires_at": base + 86_400,
            },
        },
    )
    package = SiteAiPackage(
        id=32,
        apex_domain_id=31,
        apex_hostname="example.com",
        package_path=str(package_path),
        package_version="test-v1",
        status="approved",
        failure_summary_json={"created_at": base + 1},
        review_checkpoint_json={"created_at": base + 2, "action": "continue"},
    )
    record = SiteAiRecordView(
        id=33,
        apex_domain_id=31,
        site_package_id=32,
        source_url="https://example.com/a",
        record_key="a",
        record_type="article",
        stage="production",
        record_json={
            "source_url": "https://example.com/a",
            "crawl_time": base + 3,
            "title": "Archived page",
        },
    )
    db.add_all([apex, package, record])
    db.commit()
    monkeypatch.setattr(
        "webarchiver.api.review_dossier.read_package_assets", lambda _path: {}
    )
    monkeypatch.setattr("webarchiver.api.review_dossier.read_global_assets", lambda: {})
    monkeypatch.setattr(
        "webarchiver.api.review_dossier.package_diff_summary", lambda **_kwargs: {}
    )

    packages = client.get("/api/site-ai/packages")
    dossier = client.get("/api/site-ai/packages/32")
    apex_table = client.get("/api/tables/apex_domains")
    package_table = client.get("/api/tables/site_ai_packages")
    record_table = client.get("/api/tables/site_ai_record_views")

    assert all(
        response.status_code == 200
        for response in (
            packages,
            dossier,
            apex_table,
            package_table,
            record_table,
        )
    )
    listed_package = packages.json()["items"][0]
    assert listed_package["review_checkpoint"]["created_at"] == base + 2
    review = dossier.json()
    assert review["failure_summary"]["created_at"] == base + 1
    assert review["records"][0]["record"]["crawl_time"] == base + 3

    notes = apex_table.json()["items"][0]["notes_json"]
    assert notes["site_ai_generation"] == {
        "started_at": base,
        "finished_at": base + 3,
    }
    assert notes["site_ai_generation_lease"] == {
        "started_at": base,
        "expires_at": base + 86_400,
    }
    assert package_table.json()["items"][0]["failure_summary_json"][
        "created_at"
    ] == base + 1
    assert record_table.json()["items"][0]["record_json"]["crawl_time"] == base + 3
