from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import (
    ApexDomain,
    CrawlerScript,
    SiteAiPackage,
    SiteAiTrialRun,
)
from webarchiver.db.session import Base
from webarchiver.site_ai.governance_locks import (
    PackageGovernanceIdentity,
    SiteAiGovernanceConflict,
    TrialGovernanceIdentity,
)
from webarchiver.site_ai.package_governance import record_production_success
from webarchiver.site_ai.trial_governance import (
    compact_failure_evidence,
    current_trial_run,
    record_trial_failure,
    record_trial_success,
)


@pytest.fixture
def session_factory():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()


def test_record_trial_success_promotes_after_manifest_required_successes(
    session_factory,
) -> None:
    with session_factory() as db:
        _apex, package, trial = _staging_rows(db)

        result = record_trial_success(
            db,
            identity=TrialGovernanceIdentity.capture(package, trial),
        )

        assert result is trial
        assert trial.executed_url_count == 2
        assert trial.successful_url_count == 2
        assert trial.consecutive_successes == 2
        assert trial.status == "candidate"
        assert trial.acceptance_status == "accepted"
        assert package.consecutive_successes == 2
        assert package.status == "candidate"


def test_stale_success_cannot_revive_a_failed_trial(session_factory) -> None:
    with session_factory() as seed:
        _apex, package, trial = _staging_rows(seed)
        package_id = package.id
        trial_id = trial.id

    with session_factory() as stale:
        stale_package = stale.get(SiteAiPackage, package_id)
        stale_trial = stale.get(SiteAiTrialRun, trial_id)
        identity = TrialGovernanceIdentity.capture(stale_package, stale_trial)
        stale.commit()

        with session_factory() as failing:
            record_trial_failure(
                failing,
                identity=identity,
                failure=RuntimeError("authored failure"),
            )
            failing.commit()

        with pytest.raises(SiteAiGovernanceConflict, match="changed state"):
            record_trial_success(
                stale,
                identity=identity,
            )
        stale.rollback()

    with session_factory() as verify:
        assert verify.get(SiteAiPackage, package_id).status == "frozen"
        assert verify.get(SiteAiTrialRun, trial_id).status == "failed"


def test_missing_running_trial_fails_closed_without_fabricating_one(
    session_factory,
) -> None:
    with session_factory() as db:
        _apex, package, trial = _staging_rows(db)
        db.delete(trial)
        db.commit()

        with pytest.raises(SiteAiGovernanceConflict, match="0 running trial rows"):
            current_trial_run(db, package)

        assert db.query(SiteAiTrialRun).count() == 0


def test_stale_production_success_refreshes_count_under_governance_lock(
    session_factory,
) -> None:
    with session_factory() as seed:
        package = _production_package(seed)
        package_id = package.id

    with session_factory() as stale:
        stale_package = stale.get(SiteAiPackage, package_id)
        identity = PackageGovernanceIdentity.capture(stale_package)
        stale.commit()

        with session_factory() as concurrent:
            record_production_success(concurrent, identity=identity)
            concurrent.commit()

        record_production_success(stale, identity=identity)
        stale.commit()

    with session_factory() as verify:
        assert verify.get(SiteAiPackage, package_id).production_success_count == 2


def test_production_settlement_rejects_a_changed_apex_route(
    session_factory,
) -> None:
    with session_factory() as db:
        package = _production_package(db)
        identity = PackageGovernanceIdentity.capture(package)
        apex = db.get(ApexDomain, package.apex_domain_id)
        apex.route_script_id = 0
        db.commit()

        with pytest.raises(SiteAiGovernanceConflict, match="active production route"):
            record_production_success(db, identity=identity)
        db.rollback()

        assert db.get(SiteAiPackage, package.id).production_success_count == 0


def test_compact_failure_evidence_truncates_nested_values_and_holds_after_rewrite_limit() -> None:
    failure = RuntimeError("x" * 400)
    failure.failure_kind = "record_assert_fail"  # type: ignore[attr-defined]
    failure.evidence = {  # type: ignore[attr-defined]
        "detail": "y" * 500,
        "items": list(range(12)),
        "nested": {"html": "z" * 500},
    }

    payload = compact_failure_evidence(failure, rewrite_failures=5)

    assert payload["error_kind"] == "record_assert_fail"
    assert payload["reason"] == "site_ai_trial_failed"
    assert payload["next_action"] == "review_failure"
    assert payload["failure_kind"] == "record_assert_fail"
    assert payload["message"] == "x" * 300
    assert payload["action"] == "hold_for_human"
    assert payload["raw_html_included"] is False
    assert payload["evidence"]["detail"] == "y" * 300
    assert payload["evidence"]["items"] == [str(value) for value in range(10)]
    assert payload["evidence"]["nested"]["html"] == "z" * 300


def _staging_rows(db):
    apex = ApexDomain(apex_hostname="example.com", status="active")
    db.add(apex)
    db.flush()
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        apex_hostname=apex.apex_hostname,
        script_id=None,
        package_path="/tmp/example-package",
        package_version="v1",
        status="staging",
        staging_run_id="staging-1",
        manifest_json={"trial_policy": {"required_consecutive_successes": 2}},
        consecutive_successes=1,
    )
    db.add(package)
    db.flush()
    trial = SiteAiTrialRun(
        site_package_id=package.id,
        apex_domain_id=apex.id,
        script_id=None,
        staging_run_id=package.staging_run_id,
        executed_url_count=1,
        successful_url_count=1,
        consecutive_successes=1,
        status="running",
        acceptance_status="not_evaluated",
        acceptance_reason="awaiting_required_consecutive_successes",
    )
    db.add(trial)
    db.commit()
    return apex, package, trial


def _production_package(db):
    script = CrawlerScript(
        script_path="/tmp/example-package/router.py",
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    apex = ApexDomain(apex_hostname="example.com", status="active")
    db.add_all([script, apex])
    db.flush()
    apex.route_script_id = script.id
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        apex_hostname=apex.apex_hostname,
        script_id=script.id,
        package_path="/tmp/example-package",
        package_version="v1",
        status="approved",
        staging_run_id="staging-1",
        production_success_count=0,
    )
    db.add(package)
    db.commit()
    return package
