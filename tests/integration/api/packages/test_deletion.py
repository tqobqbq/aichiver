from __future__ import annotations

from tests.helpers.authoring import job_with_conversation
from tests.helpers.routing import route, state

from datetime import UTC, datetime

import pytest

from aichiver.db.models import ApexDomain, CrawlPlan, AuthoringWorkflow, SiteAiPackage


def test_delete_is_synchronous_and_does_not_create_a_job(api) -> None:
    client, db, console = api
    initial = db.get(SiteAiPackage, 1).current_commit_oid
    console.exports.repository.retain_revision(1, initial)
    response = client.delete("/api/site-ai/packages/1")
    assert response.status_code == 200
    assert response.json() == {"package_id": 1, "deleted": True}
    db.expire_all()
    assert db.get(SiteAiPackage, 1) is None
    assert db.query(AuthoringWorkflow).count() == 0
    assert console.exports.repository.revision_refs(1) == []
    assert db.get(ApexDomain, 1).site_ai_package_id == 0


@pytest.mark.parametrize(
    "binding", ["site_ai_package_id", "pending_site_ai_package_id"]
)
def test_delete_rejects_current_or_pending_bindings(api, binding: str) -> None:
    client, db, _console = api
    apex = db.get(ApexDomain, 1)
    if binding == "pending_site_ai_package_id":
        from tests.helpers.routing import writer
        writer(db, 1, apex_id=apex.id, operation="reuse", state="draining")
    else:
        apex.site_ai_package_id = 1
    db.commit()
    response = client.delete("/api/site-ai/packages/1")
    assert response.status_code == 409
    db.refresh(apex)
    assert (route(apex).pending_package_id if binding == "pending_site_ai_package_id" else apex.site_ai_package_id) == 1
    assert state(db.get(SiteAiPackage, 1)) == ("waiting" if binding == "pending_site_ai_package_id" else "ready")
    assert db.query(AuthoringWorkflow).count() == int(binding == "pending_site_ai_package_id")


def test_delete_requires_enabled_plan_to_be_disabled_first(api) -> None:
    client, db, _console = api
    plan = CrawlPlan(
        site_ai_package_id=1,
        task_name="refresh",
        enabled=True,
        interval_seconds=60,
        next_run_at=datetime.now(UTC),
    )
    db.add(plan)
    db.commit()
    response = client.delete("/api/site-ai/packages/1")
    assert response.status_code == 409
    assert "enabled plan" in response.json()["detail"]
    plan.enabled = False
    db.commit()
    response = client.delete("/api/site-ai/packages/1")
    assert response.status_code == 200
    db.expire_all()
    assert db.query(CrawlPlan).count() == 0


def test_delete_rejects_an_unfinished_job(api) -> None:
    client, db, _console = api
    db.add(
        job_with_conversation(db,
            apex_domain_id=1,
            target_package_id=1,
            operation="repair",
            state="queued",
        )
    )
    db.commit()
    response = client.delete("/api/site-ai/packages/1")
    assert response.status_code == 409
    assert "unfinished authoring job" in response.json()["detail"]
    assert db.get(SiteAiPackage, 1) is not None


def test_delete_discards_terminal_job_facts(api) -> None:
    client, db, _console = api
    db.add(
        job_with_conversation(db,
            apex_domain_id=1,
            target_package_id=1,
            operation="repair",
            state="failed",
        )
    )
    db.commit()
    assert client.delete("/api/site-ai/packages/1").status_code == 200
    db.expire_all()
    assert db.query(AuthoringWorkflow).count() == 0


def test_delete_rejects_default_and_missing_packages(api) -> None:
    client, db, _console = api
    assert client.delete("/api/site-ai/packages/0").status_code == 409
    assert client.delete("/api/site-ai/packages/99").status_code == 404
    assert (state(db.get(SiteAiPackage, 0)) == "ready")
    assert (state(db.get(SiteAiPackage, 1)) == "ready")
