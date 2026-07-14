from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.api.runtime import SiteAiReviewService
from webarchiver.db.models import SiteAiPackage
from webarchiver.db.session import Base
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


def test_package_review_exposes_codec_contracts_not_retired_route_contract(tmp_path, monkeypatch) -> None:
    db = _db_session()
    try:
        package_dir = tmp_path / "site_packages" / "7"
        _write_package(package_dir)
        manifest = {
            "apex_hostname": "example.com",
            "apex_domain_id": 7,
            "status": "approved",
            "storage_policy": {"use_custom_tables": False},
            "crawlers": [{"script_id": 1, "script": "0.py", "codec": "0.codec.html"}],
        }
        package = SiteAiPackage(
            id=7,
            apex_domain_id=7,
            script_id=1,
            apex_hostname="example.com",
            package_path=str(package_dir),
            package_version="test-v1",
            status="approved",
            manifest_json=manifest,
            contract_json={"routes": [{"name": "retired", "url_patterns": ["*"]}]},
        )
        db.add(package)
        db.flush()
        monkeypatch.setattr("webarchiver.api.review_dossier.records_for_package", lambda *args, **kwargs: [])
        monkeypatch.setattr("webarchiver.api.review_dossier.read_package_assets", lambda _path: {})
        monkeypatch.setattr("webarchiver.api.review_dossier.read_global_assets", lambda: {})
        monkeypatch.setattr("webarchiver.api.review_dossier.package_diff_summary", lambda **kwargs: {})

        review = SiteAiReviewService(generation_service=MagicMock()).package_review(db, package_id=7)

        assert "contract" not in review
        assert review["codec_contracts"][0]["script"] == "0.py"
        assert review["codec_contracts"][0]["codec"] == "0.codec.html"
        assert review["codec_contracts"][0]["record_schema"]["record_type"] == "article"
        behavior = review["script_behavior_summary"]
        assert "route_names" not in behavior
        assert "route_patterns" not in behavior
        assert behavior["crawler_artifacts"] == [{"script_id": 1, "script": "0.py", "codec": "0.codec.html", "active": True}]
    finally:
        db.close()


def test_package_review_reports_registered_crawl_plans(tmp_path, monkeypatch) -> None:
    from datetime import UTC, datetime

    from webarchiver.db.models import CrawlPlan

    db = _db_session()
    try:
        package_dir = tmp_path / "site_packages" / "7"
        _write_package(package_dir)
        package = SiteAiPackage(
            id=7,
            apex_domain_id=7,
            script_id=1,
            apex_hostname="example.com",
            package_path=str(package_dir),
            package_version="test-v1",
            status="approved",
            manifest_json={
                "apex_hostname": "example.com",
                "apex_domain_id": 7,
                "status": "approved",
                "crawlers": [{"script_id": 1, "script": "0.py", "codec": "0.codec.html"}],
            },
        )
        db.add(package)
        db.add(
            CrawlPlan(
                route_script_id=1,
                entrypoint="plans.py:incremental",
                interval_seconds=3600,
                status="degraded",
                next_run_at=datetime(2026, 7, 14, tzinfo=UTC),
                consecutive_failures=5,
                last_error="AssertionError: ordering violated",
            )
        )
        db.flush()
        monkeypatch.setattr("webarchiver.api.review_dossier.records_for_package", lambda *args, **kwargs: [])
        monkeypatch.setattr("webarchiver.api.review_dossier.read_package_assets", lambda _path: {})
        monkeypatch.setattr("webarchiver.api.review_dossier.read_global_assets", lambda: {})
        monkeypatch.setattr("webarchiver.api.review_dossier.package_diff_summary", lambda **kwargs: {})

        review = SiteAiReviewService(generation_service=MagicMock()).package_review(db, package_id=7)

        assert "autonomy_resource_plan" not in review
        [plan] = review["crawl_plans"]
        assert plan["next_run_at"].startswith("2026-07-14T00:00:00")  # sqlite drops tzinfo
        del plan["next_run_at"]
        assert plan == {
            "entrypoint": "plans.py:incremental",
            "interval_seconds": 3600,
            "status": "degraded",
            "last_run_at": None,
            "consecutive_failures": 5,
            "last_error": "AssertionError: ordering violated",
        }
    finally:
        db.close()


def _db_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    return Session()


def _write_package(package_dir: Path) -> None:
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "manifest.json").write_text(
        (
            '{"apex_hostname":"example.com","apex_domain_id":7,"status":"approved",'
            '"crawlers":[{"script_id":1,"script":"0.py","codec":"0.codec.html"}]}\n'
        ),
        encoding="utf-8",
    )
    (package_dir / "0.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package_dir / "0.codec.html").write_text(to_codec_html(_template()), encoding="utf-8")


def _template() -> Template:
    return Template(
        page_type="article",
        meta={
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url", "title"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title"]},
        },
        parts=["<main><h1>", Hole(field="title"), "</h1></main>"],
    )
