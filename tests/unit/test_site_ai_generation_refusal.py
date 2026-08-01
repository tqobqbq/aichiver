from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage
from webarchiver.db.session import Base
from webarchiver.site_ai.generation_workflow import (
    generate_for_apex,
    rewrite_frozen_package,
)
from webarchiver.site_ai.generation_payloads import refusal_package_dir
from webarchiver.site_ai.package_paths import site_package_dir
from webarchiver.site_ai.path_safety import path_is_under
from webarchiver.site_ai.policy import ApexGenerationSignal


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture(autouse=True)
def isolated_script_root(monkeypatch, tmp_path: Path) -> Path:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: scripts_root,
    )
    return scripts_root


def _signal() -> ApexGenerationSignal:
    return ApexGenerationSignal(
        eligible=True,
        reason="generation_score_threshold",
        trigger="generation_score_threshold",
        success_count=11,
        failure_count=0,
        generation_score=110,
        site_ai_generation_attempt_count=0,
        next_generation_score=100,
        route_script_id=0,
    )


def _refusing_agent(reason: str):
    def run(active_db, **_kwargs):
        assert active_db.in_transaction() is False
        return {
            "status": "refused",
            "refusal": {
                "reason": reason,
                "recommended_action": "human_review_required",
            },
        }

    return run


def _unused_storage():
    raise AssertionError("refusal settlement must not construct artifact storage")


def test_refusal_review_path_rejects_symlink_into_production(
    isolated_script_root: Path,
) -> None:
    production = site_package_dir(0)
    production.mkdir(parents=True)
    review_link = isolated_script_root / ".site_ai_reviews"
    review_link.symlink_to(production, target_is_directory=True)

    with pytest.raises(ValueError, match="outside production"):
        refusal_package_dir(1, "a" * 32)

    assert not Path(production, "refusals").exists()


def test_initial_refusal_keeps_default_route_and_uses_review_only_path(
    db,
    isolated_script_root: Path,
) -> None:
    apex = ApexDomain(
        apex_hostname="example.com",
        status="active",
        route_script_id=0,
    )
    db.add(apex)
    db.commit()

    result = generate_for_apex(
        db,
        apex,
        _signal(),
        now_fn=lambda: datetime(2026, 7, 29, tzinfo=UTC),
        agent_generation_fn=_refusing_agent("no stable entity schema"),
        storage_factory=_unused_storage,
    )

    db.refresh(apex)
    package = db.get(SiteAiPackage, result["site_package_id"])
    production_root = site_package_dir(0).parent
    assert result["status"] == "refused"
    assert result["refusal"] == {
        "reason": "no stable entity schema",
        "recommended_action": "keep_default_capture",
    }
    assert apex.status == "active"
    assert apex.route_script_id == 0
    assert package.status == "refused"
    assert package.script_id is None
    assert package.manifest_json["review_only"] is True
    assert package.manifest_json["production_eligible"] is False
    assert package.change_plan_json["recommended_action"] == "keep_default_capture"
    assert package.change_plan_json["rollback_plan"] == "Continue default capture."
    assert path_is_under(package.package_path, isolated_script_root / ".site_ai_reviews")
    assert not path_is_under(package.package_path, production_root)
    assert Path(package.package_path, "reviews", "review_history.jsonl").is_file()


def test_rewrite_refusal_preserves_frozen_package_and_paused_apex(
    db,
    isolated_script_root: Path,
) -> None:
    script = CrawlerScript(
        script_path="/reviewed/old.py",
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    apex = ApexDomain(
        apex_hostname="example.com",
        status="paused",
        route_script_id=0,
    )
    db.add_all([script, apex])
    db.flush()
    apex.route_script_id = script.id
    predecessor = SiteAiPackage(
        apex_domain_id=apex.id,
        apex_hostname=apex.apex_hostname,
        script_id=script.id,
        package_path="/reviewed/old-package",
        package_version="old",
        staging_run_id="old-run",
        status="frozen",
        failure_summary_json={"reason": "schema drift"},
    )
    db.add(predecessor)
    db.commit()

    result = rewrite_frozen_package(
        db,
        package_id=predecessor.id,
        instruction="repair schema drift",
        now_fn=lambda: datetime(2026, 7, 29, tzinfo=UTC),
        agent_generation_fn=_refusing_agent("replacement remains unstable"),
        storage_factory=_unused_storage,
    )

    db.refresh(apex)
    db.refresh(predecessor)
    refusal = db.get(SiteAiPackage, result["site_package_id"])
    production_root = site_package_dir(script.id).parent
    assert result["status"] == "refused"
    assert result["refusal"] == {
        "reason": "replacement remains unstable",
        "recommended_action": "human_review_required",
    }
    assert result["previous_package_status"] == "frozen"
    assert result["apex_status"] == "paused"
    assert predecessor.status == "frozen"
    assert predecessor.failure_summary_json == {"reason": "schema drift"}
    assert apex.status == "paused"
    assert apex.route_script_id == script.id
    assert refusal.status == "refused"
    assert refusal.manifest_json["review_only"] is True
    assert refusal.manifest_json["predecessor_package_id"] == predecessor.id
    assert refusal.change_plan_json["predecessor_package_id"] == predecessor.id
    assert refusal.change_plan_json["rollback_plan"] == (
        "Keep the apex paused and the predecessor frozen pending human review."
    )
    assert path_is_under(refusal.package_path, isolated_script_root / ".site_ai_reviews")
    assert not path_is_under(refusal.package_path, production_root)
