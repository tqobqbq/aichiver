from __future__ import annotations
from tests.helpers.routing import route, state

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from migagent import RunMetrics
from sqlalchemy import func, select

from aichiver.api.deps import db_session
from aichiver.api.packages import router
from aichiver.api.packages.dependencies import console_service
from aichiver.authoring.llm import LLMError
from aichiver.authoring.state import WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage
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
        metrics=RunMetrics(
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
    assert detail["resumable"] is True and detail["review_owner"] is None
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
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 1

    monkeypatch.setattr(workflow.generator, "select_target", original)
    workflow.reconcile()  # Discovery registers a separate Authoring job.
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "awaiting_review"
    assert workflow.job(job.job_id).claim_epoch == 3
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


@pytest.mark.parametrize("repair", [False, True])
def test_authoring_recovery_still_requires_and_preserves_workspace(workflow, client, monkeypatch, repair):
    original = workflow.generator.generate

    def unavailable(request):
        (request.workspace / "saved-progress.txt").write_text("retained")
        raise _capacity_error()

    monkeypatch.setattr(workflow.generator, "generate", unavailable)
    job = workflow.begin(repair=repair)
    with pytest.raises(LLMError, match="at capacity"):
        workflow.service.run_once(job.job_id)
    assert workflow.workspaces.recovery_available(job.job_id)
    detail = client.get(f"/api/site-ai/jobs/{job.job_id}").json()
    listing = client.get("/api/site-ai/jobs").json()["items"][0]
    assert "runtime_error" not in listing
    assert detail == {**listing, "runtime_error": None, "review_evidence": {"submission": None, "validation": None}}
    assert detail["resumable"] is True and detail["allowed_actions"] == ["resume"]
    assert client.post(f"/api/site-ai/jobs/{job.job_id}/resume").status_code == 202

    def resumed(request):
        assert (request.workspace / "saved-progress.txt").read_text() == "retained"
        return original(request)

    monkeypatch.setattr(workflow.generator, "generate", resumed)
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "awaiting_review"


def test_authoring_failure_without_workspace_cannot_be_resumed(workflow, client):
    job = workflow.begin(repair=True)
    with workflow.sessions() as db:
        AuthoringJobRepository(db).finish(job.job_id, state="failed", reason="not recoverable")
        db.commit()
    with pytest.raises(WorkflowConflict, match="no retained recovery workspace"):
        workflow.service.resume_failed(job.job_id)
    payload = client.get("/api/site-ai/jobs").json()["items"][0]
    assert payload["resumable"] is False and payload["allowed_actions"] == []
    assert payload["review_owner"] is None


@pytest.mark.parametrize("action,state", [("accept", "publishing"), ("reject", "rejected"), ("modify", "generating")])
@pytest.mark.parametrize("change_policy", [False, True])
def test_automatic_review_rejects_manual_api_immediately_then_allows_fallback(
    workflow, client, action, state, change_policy,
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace

    from aichiver.authoring.execution_policy import Scene, default_execution_policy

    policy = default_execution_policy()
    policy.configuration.scenes[Scene.REVIEW.value].profiles = ["default"]
    policy.review_loop.max_revision_rounds = 0
    workflow.service.execution_policy = lambda: policy
    started, release = Event(), Event()

    def review(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return SimpleNamespace(action="modify", reason="Needs a human decision")

    workflow.generator.review = review
    job = workflow.begin()
    with ThreadPoolExecutor(max_workers=2) as pool:
        automatic = pool.submit(workflow.service.run_once, job.job_id)
        try:
            assert started.wait(3)
            if change_policy:
                policy.configuration.scenes[Scene.REVIEW.value].profiles = ["human"]
            detail = client.get(f"/api/site-ai/jobs/{job.job_id}").json()
            listing = client.get("/api/site-ai/jobs").json()["items"][0]
            assert "runtime_error" not in listing
            assert detail == {**listing, "runtime_error": None, "review_evidence": {"submission": None, "validation": None}}
            assert detail["review_owner"] == "automatic"
            assert detail["resumable"] is False and detail["allowed_actions"] == ["cancel"]
            request = {
                "action": action, "expected_candidate_commit_oid": detail["candidate_commit_oid"],
                "expected_review_epoch": detail["claim_epoch"],
            }
            if action == "modify":
                request["instruction"] = "Operator revision"
            manual = pool.submit(client.post, f"/api/site-ai/jobs/{job.job_id}/review", json=request)
            response = manual.result(timeout=2)
            assert response.status_code == 409
            assert response.json()["detail"] == "automatic review owns this candidate"
            assert not automatic.done()
        finally:
            release.set()
        assert automatic.result(timeout=3)
    fallback = client.get("/api/site-ai/jobs").json()["items"][0]
    assert fallback["review_owner"] == "human"
    assert fallback["allowed_actions"] == ["accept", "cancel", "modify", "reject"]
    assert workflow.job(job.job_id).manual_review_required
    response = client.post(f"/api/site-ai/jobs/{job.job_id}/review", json=request)
    assert response.status_code == 202, response.text
    assert response.json() == {"job_id": job.job_id, "state": state}
