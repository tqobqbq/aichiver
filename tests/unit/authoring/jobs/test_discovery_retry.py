from __future__ import annotations
from tests.helpers.routing import route, state

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from aichiver.api.deps import db_session
from aichiver.api.packages import router
from aichiver.api.packages.dependencies import console_service
from aichiver.authoring.llm import LLMError, TurnMetrics
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.packages.console.service import SiteAiConsoleService


@pytest.fixture
def client(workflow):
    app = FastAPI()
    app.include_router(router)

    def session():
        with workflow.sessions() as db:
            yield db

    app.dependency_overrides[db_session] = session
    app.dependency_overrides[console_service] = lambda: SiteAiConsoleService(
        layout=None, exports=None, workflow=workflow.service,
    )
    with TestClient(app) as result:
        yield result


def _capacity_error(recoverable=True):
    return LLMError(
        "Selected model is at capacity. Please try a different model.",
        metrics=TurnMetrics(
            adapter="fake", model="fake", effort="max", elapsed_seconds=1.0,
            failure_category="model_unavailable" if recoverable else "invalid_output",
        ),
    )


@pytest.mark.parametrize("recoverable", [True, False])
def test_failed_discovery_reason_and_same_job_requeue_through_api(workflow, client, monkeypatch, recoverable):
    original = workflow.generator.select_target
    failure = _capacity_error(recoverable)

    def unavailable(*args, **kwargs):
        raise failure

    monkeypatch.setattr(workflow.generator, "select_target", unavailable)
    job = workflow.begin()
    with pytest.raises(LLMError, match="at capacity"):
        workflow.service.run_once(job.job_id)

    detail = client.get(f"/api/site-ai/jobs/{job.job_id}").json()
    assert detail["state"] == "failed"
    assert detail["resolution"] == f"LLMError: {failure}"
    assert detail["allowed_actions"] == ["resume"]
    assert detail["target_package_id"] is None
    assert client.get("/api/site-ai/jobs").json()["items"][0]["resolution"] == detail["resolution"]
    assert not workflow.workspaces.recovery_available(job.job_id)
    with workflow.sessions() as db:
        assert not route(db.get(ApexDomain, 1)).binding_pending
        assert (state(db.get(SiteAiPackage, 1)) == "ready")

    # Requeuing is explicit; the failed task is not picked up automatically.
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "failed"
    response = client.post(f"/api/site-ai/jobs/{job.job_id}/resume")
    assert response.status_code == 202, response.text
    assert response.json() == {"job_id": job.job_id, "state": "queued"}
    assert client.post(f"/api/site-ai/jobs/{job.job_id}/resume").status_code == 409
    assert workflow.job(job.job_id).resolution is None
    with workflow.sessions() as db:
        apex = db.get(ApexDomain, 1)
        assert route(apex).binding_pending and route(apex).pending_package_id is None
        assert db.scalar(select(func.count()).select_from(LlmJob)) == 1

    monkeypatch.setattr(workflow.generator, "select_target", original)
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "awaiting_review"
    assert workflow.job(job.job_id).claim_epoch == 2
    assert len(workflow.generator.discovery) == 1


@pytest.mark.parametrize("blocker", ["blacklist", "another_job"])
def test_discovery_retry_respects_current_apex_governance(workflow, client, blocker):
    job = workflow.begin()
    with workflow.sessions() as db:
        store = AuthoringJobRepository(db)
        store.finish(job.job_id, state="failed", reason="provider unavailable")
        if blocker == "blacklist":
            store.blacklist_apex(1)
        else:
            store.begin_apex_workflow(1)
        db.commit()
    response = client.post(f"/api/site-ai/jobs/{job.job_id}/resume")
    assert response.status_code == 409, response.text
    assert workflow.job(job.job_id).state == "failed"
    assert workflow.job(job.job_id).resolution == "provider unavailable"


def test_authoring_recovery_still_requires_and_preserves_workspace(workflow, monkeypatch):
    original = workflow.generator.generate

    def unavailable(request):
        (request.workspace / "saved-progress.txt").write_text("retained")
        raise _capacity_error()

    monkeypatch.setattr(workflow.generator, "generate", unavailable)
    job = workflow.begin(repair=True)
    with pytest.raises(LLMError, match="at capacity"):
        workflow.service.run_once(job.job_id)
    assert workflow.workspaces.recovery_available(job.job_id)
    assert workflow.service.resume_failed(job.job_id).state == "queued"

    def resumed(request):
        assert (request.workspace / "saved-progress.txt").read_text() == "retained"
        return original(request)

    monkeypatch.setattr(workflow.generator, "generate", resumed)
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "awaiting_review"


def test_authoring_failure_without_workspace_cannot_be_resumed(workflow):
    job = workflow.begin(repair=True)
    with workflow.sessions() as db:
        AuthoringJobRepository(db).finish(job.job_id, state="failed", reason="not recoverable")
        db.commit()
    with pytest.raises(WorkflowConflict, match="no retained recovery workspace"):
        workflow.service.resume_failed(job.job_id)
