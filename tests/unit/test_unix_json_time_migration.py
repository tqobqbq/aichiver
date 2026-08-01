from __future__ import annotations

import importlib

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicTermStatus
from webarchiver.db.models import (
    ApexDomain,
    Base,
    SiteAiPackage,
    SiteAiRecordView,
    TopicTermCandidate,
)


def _migration():
    return importlib.import_module("migrations.versions.0106_unix_json_times")


def _operations(connection) -> Operations:
    return Operations(MigrationContext.configure(connection))


def test_upgrade_normalizes_only_platform_owned_json_time_paths(monkeypatch) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        apex = ApexDomain(
            id=1,
            apex_hostname="example.com",
            notes_json={
                "site_ai_generation": {
                    "started_at": "2026-07-29T08:00:00.900000+08:00",
                    "finished_at": "2026-07-29T00:00:03.500000Z",
                    "operator_time": "2020-01-01T00:00:00Z",
                },
                "site_ai_generation_lease": {
                    "started_at": "2026-07-29T00:00:00+00:00",
                    "expires_at": "2026-07-30T00:00:00+00:00",
                },
                "authored": {"created_at": "2020-01-01T00:00:00Z"},
            },
        )
        package = SiteAiPackage(
            id=2,
            apex_domain_id=1,
            apex_hostname="example.com",
            package_path="site_packages/2",
            failure_summary_json={
                "created_at": "2026-07-29T00:00:01.999999+00:00",
                "evidence_time": "2020-01-01T00:00:00Z",
            },
            review_checkpoint_json={
                "created_at": "2026-07-29T00:00:02Z",
                "llm_review_summary": {
                    "checkpoint": {"created_at": "2026-07-29T00:00:02Z"},
                    "failure_summary": {"created_at": "2026-07-29T00:00:01Z"},
                    "recent_records": [
                        {"fields": {"crawl_time": "2026-07-29T00:00:03.4Z"}}
                    ],
                },
            },
        )
        record = SiteAiRecordView(
            id=3,
            apex_domain_id=1,
            site_package_id=2,
            source_url="https://example.com/a",
            record_key="a",
            record_type="article",
            stage="production",
            record_json={
                "crawl_time": "2026-07-29T00:00:03.999999Z",
                "published_at": "2020-01-01T00:00:00Z",
            },
        )
        candidate = TopicTermCandidate(
            id=4,
            term="archive",
            status=TopicTermStatus.APPROVED,
            evidence_json={
                "last_review": {"reviewed_at": "2026-07-29T00:00:04Z"},
                "reviews": [
                    {"reviewed_at": "2026-07-29T00:00:04.9+00:00"},
                    {"reviewed_at": 1_000},
                ],
                "source_time": "2020-01-01T00:00:00Z",
            },
        )
        db.add_all([apex, package, record, candidate])
        db.commit()

    migration = _migration()
    with engine.begin() as connection:
        monkeypatch.setattr(migration, "op", _operations(connection))
        migration.upgrade()

    expected = 1_785_283_200
    with Session(engine) as db:
        apex = db.get(ApexDomain, 1)
        state = apex.notes_json["site_ai_generation"]
        assert state["started_at"] == expected
        assert state["finished_at"] == expected + 3
        assert state["operator_time"] == "2020-01-01T00:00:00Z"
        assert apex.notes_json["site_ai_generation_lease"] == {
            "started_at": expected,
            "expires_at": expected + 86_400,
        }
        assert apex.notes_json["authored"]["created_at"] == "2020-01-01T00:00:00Z"

        package = db.get(SiteAiPackage, 2)
        assert package.failure_summary_json["created_at"] == expected + 1
        assert package.failure_summary_json["evidence_time"] == "2020-01-01T00:00:00Z"
        checkpoint = package.review_checkpoint_json
        assert checkpoint["created_at"] == expected + 2
        summary = checkpoint["llm_review_summary"]
        assert summary["checkpoint"]["created_at"] == expected + 2
        assert summary["failure_summary"]["created_at"] == expected + 1
        assert summary["recent_records"][0]["fields"]["crawl_time"] == expected + 3

        record = db.get(SiteAiRecordView, 3)
        assert record.record_json == {
            "crawl_time": expected + 3,
            "published_at": "2020-01-01T00:00:00Z",
        }
        evidence = db.get(TopicTermCandidate, 4).evidence_json
        assert evidence["last_review"]["reviewed_at"] == expected + 4
        assert [row["reviewed_at"] for row in evidence["reviews"]] == [
            expected + 4,
            1_000,
        ]
        assert evidence["source_time"] == "2020-01-01T00:00:00Z"
    engine.dispose()


def test_migration_floor_handles_pre_epoch_instants() -> None:
    migration = _migration()
    assert migration._parse_unix_second("1969-12-31T23:59:59.5Z") == -1
    assert migration._parse_unix_second("1970-01-01T00:00:00.999999Z") == 0
    assert migration._parse_unix_second("2026-07-29T00:00:00") is None
    assert migration._parse_unix_second(1_000) is None


def test_downgrade_is_explicitly_irreversible() -> None:
    migration = _migration()
    try:
        migration.downgrade()
    except RuntimeError as exc:
        assert "irreversible" in str(exc)
    else:  # pragma: no cover - assertion branch
        raise AssertionError("0106 downgrade unexpectedly succeeded")
