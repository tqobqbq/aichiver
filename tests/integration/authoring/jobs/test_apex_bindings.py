"""Activation applies a validated job's additional apex bindings in its own transaction."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from aichiver.authoring.state import STATE_CANCELLED, STATE_SUCCEEDED, WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, CrawlPlan, AuthoringWorkflow, SiteAiPackage

TARGET, OTHER = 1, 2
CANDIDATE = "a" * 40


@pytest.fixture
def sessions(postgres_session_factory):
    with postgres_session_factory() as db:
        db.add_all([
            SiteAiPackage(id=0),
            SiteAiPackage(id=TARGET, current_commit_oid="1" * 40),
            SiteAiPackage(id=OTHER, current_commit_oid="2" * 40),
        ])
        db.flush()
        db.add_all([
            ApexDomain(id=1, apex_hostname="main-site.net", site_ai_package_id=0),
            ApexDomain(id=2, apex_hostname="media-host.net", site_ai_package_id=0),
            ApexDomain(id=3, apex_hostname="api-host.net", site_ai_package_id=OTHER),
            ApexDomain(id=4, apex_hostname="contested-host.net", site_ai_package_id=0),
        ])
        db.flush()
        due = datetime.now(UTC) + timedelta(hours=1)
        db.add_all([
            CrawlPlan(site_ai_package_id=OTHER, apex_domain_id=3, task_name="api", interval_seconds=60,
                      enabled=True, schedule_version=0, consecutive_failures=0, next_run_at=due),
            CrawlPlan(site_ai_package_id=OTHER, apex_domain_id=None, task_name="all", interval_seconds=60,
                      enabled=True, schedule_version=0, consecutive_failures=0, next_run_at=due),
        ])
        db.commit()
    return postgres_session_factory


def _publishing(sessions, hostnames):
    """A reuse job for main-site.net, validated and claimed for publication."""
    with sessions() as db:
        store = AuthoringJobRepository(db)
        job = store.begin_apex_workflow(1)
        token, _ = store.take_claim(job.job_id)
        store.start_generation(token)
        store.select_existing_target(token, TARGET, "same works as package 1")
        job = store.begin_update(token)
        store.mark_validating(token, CANDIDATE, store.apex_binding_plan(job, hostnames))
        candidate = store.mark_publishing(token, CANDIDATE)
        db.commit()
    with sessions() as db:
        store = AuthoringJobRepository(db)
        token, job = store.take_claim(candidate.job_id)
        db.commit()
    return job, token


def _activate(sessions, job, token) -> None:
    with sessions() as db:
        AuthoringJobRepository(db).activate(
            job.job_id, token.epoch, package_id=TARGET, commit_oid=CANDIDATE, frontend_name=None,
        )
        db.commit()


def _routes(sessions) -> dict[str, int]:
    with sessions() as db:
        return dict(db.execute(select(ApexDomain.apex_hostname, ApexDomain.site_ai_package_id)).all())


def _plans(sessions) -> dict[str, tuple[bool, int]]:
    with sessions() as db:
        return {row.task_name: (row.enabled, row.schedule_version) for row in db.execute(
            select(CrawlPlan.task_name, CrawlPlan.enabled, CrawlPlan.schedule_version))}


@pytest.mark.parametrize("change", ["version", "main_apex"])
def test_publication_cannot_overwrite_a_changed_baseline(sessions, change):
    job, token = _publishing(sessions, ["api-host.net"])
    with sessions.begin() as db:
        if change == "version":
            db.get(SiteAiPackage, TARGET).current_commit_oid = "b" * 40
        else:
            db.get(ApexDomain, 1).site_ai_package_id = OTHER
    routes = _routes(sessions)
    plans = _plans(sessions)
    with pytest.raises(WorkflowConflict, match="activation baseline changed"):
        _activate(sessions, job, token)
    assert _routes(sessions) == routes
    assert _plans(sessions) == plans
    with sessions() as db:
        assert db.get(SiteAiPackage, TARGET).current_commit_oid == ("b" if change == "version" else "1") * 40
        assert db.get(AuthoringWorkflow, job.job_id).state == "publishing"


def test_activation_binds_planned_apexes_and_skips_the_ones_whose_routing_changed(sessions):
    with sessions() as db:
        discovery = AuthoringJobRepository(db).begin_apex_workflow(2)
        db.commit()
    job, token = _publishing(sessions, ["img.media-host.net", "new-host.net", "api-host.net", "contested-host.net"])
    with sessions() as db:
        new_apex = db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == "new-host.net"))
        assert new_apex.site_ai_package_id == 0
        new_id = new_apex.id
    assert job.apex_bindings == sorted([
        {"apex_domain_id": 3, "from_package_id": OTHER},
        {"apex_domain_id": 4, "from_package_id": 0},
        {"apex_domain_id": 2, "from_package_id": 0},
        {"apex_domain_id": new_id, "from_package_id": 0},
    ], key=lambda entry: entry["apex_domain_id"])
    with sessions.begin() as db:  # Another workflow takes this apex after validation.
        db.execute(update(ApexDomain).where(ApexDomain.id == 4).values(site_ai_package_id=OTHER))

    _activate(sessions, job, token)

    assert _routes(sessions) == {
        "main-site.net": TARGET, "media-host.net": TARGET, "api-host.net": TARGET,
        "new-host.net": TARGET, "contested-host.net": OTHER,
    }
    # The package that lost api-host.net stops that apex's plan but still serves contested-host.net.
    assert _plans(sessions) == {"api": (False, 1), "all": (True, 0)}
    with sessions() as db:
        store = AuthoringJobRepository(db)
        finished = store.get_job(job.job_id)
        settled = store.get_job(discovery.job_id)
    assert finished.state == STATE_SUCCEEDED
    assert finished.resolution == (
        "Discovery: same works as package 1\n"
        "Skipped apex bindings: contested-host.net routing changed after validation"
    )
    assert settled.state == STATE_CANCELLED
    assert settled.resolution == f"Bound to package {TARGET} by job {job.job_id}."


def test_a_package_left_without_apexes_stops_its_package_wide_plans(sessions):
    job, token = _publishing(sessions, ["api-host.net"])
    _activate(sessions, job, token)
    assert _routes(sessions)["api-host.net"] == TARGET
    assert _plans(sessions) == {"api": (False, 1), "all": (False, 1)}


def test_bindings_roll_back_with_the_activation_transaction(sessions):
    job, token = _publishing(sessions, ["new-host.net", "media-host.net"])
    before = _routes(sessions)
    with sessions() as db:
        AuthoringJobRepository(db).activate(
            job.job_id, token.epoch, package_id=TARGET, commit_oid=CANDIDATE, frontend_name=None,
        )
        db.rollback()
    assert _routes(sessions) == before


def test_submission_registers_identity_without_committing_business_or_binding(sessions):
    with sessions() as db:
        store = AuthoringJobRepository(db)
        job = store.begin_apex_workflow(1)
        token, _ = store.take_claim(job.job_id)
        store.start_generation(token)
        store.select_existing_target(token, TARGET, "same site")
        job = store.begin_update(token)
        plan = store.apex_binding_plan(job, ["new-host.net"])
        assert len(plan) == 1 and plan[0]["from_package_id"] == 0
        db.rollback()
    with sessions() as db:
        registered = db.get(ApexDomain, plan[0]["apex_domain_id"])
        assert registered.apex_hostname == "new-host.net"
        assert registered.site_ai_package_id == 0
        assert db.scalar(select(AuthoringWorkflow.id)) is None
