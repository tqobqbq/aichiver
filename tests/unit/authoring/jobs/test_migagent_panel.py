from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from aichiver.api.packages import router
from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.authoring.llm import AuthoringProcessCancelled
from fastapi import FastAPI
from fastapi.testclient import TestClient

from migagent import (
    AdapterResult,
    AgentRequest,
    ErrorInfo,
    Runner,
    Runtime,
    SQLiteStore,
)


@pytest.mark.parametrize("operation", ["edit", "retry", "cancel-waiting", "cancel-running"])
def test_native_task_controls_drive_the_owning_workflow(workflow, tmp_path, monkeypatch, operation):
    job = workflow.begin()
    runner = workflow.service.engine.runner
    run_id = f"job-{job.job_id}-discovery-{job.llm_job_id}"
    entered = Event()
    calls = []

    class Adapter:
        def run(self, request, profile, *, cancel_event, **kwargs):
            calls.append(profile.model)
            entered.set()
            if operation == "cancel-running":
                assert cancel_event.wait(30)
                return AdapterResult(status="cancelled", error=ErrorInfo(category="cancelled", message="stopped"))
            if len(calls) == 1:
                return AdapterResult(status="failed", error=ErrorInfo(category="timeout", message="try again"))
            return AdapterResult(status="succeeded", structured_output={
                "action": "skip", "reason": "done", "package_id": None, "apex_id": None,
            })

    policy = workflow.service.execution_policy()
    policy.configuration.upstream.enabled = False
    monkeypatch.setattr(runner.policy_store, "read", lambda: policy.configuration)
    monkeypatch.setattr(runner, "adapter_factory", lambda name: Adapter())

    def select_target(job, *, cancel_event, run_id=run_id, **kwargs):
        request = AgentRequest(
            cwd=tmp_path, prompt="select", scene="discovery", scope_path=["authoring"],
            metadata={"job_id": job.job_id, "llm_job_id": job.llm_job_id},
        )
        result = runner.run(request, run_id=run_id, cancel_event=cancel_event, response_model=DiscoveryEnvelope)
        if result.status == "cancelled":
            raise AuthoringProcessCancelled("stopped")
        return result.validated_output

    monkeypatch.setattr(workflow.generator, "select_target", select_target)
    app = FastAPI()
    app.include_router(router)
    app.state.resources = SimpleNamespace(
        session_factory=workflow.sessions, workflow=workflow.service, authoring=workflow.generator,
        topic_page_label_provider=None, console_only=False,
    )
    workflow.service.reconcile()
    if operation == "cancel-running":
        assert entered.wait(30)
    else:
        workflow.wait_for_workers(timeout=30)
        assert workflow.service.get_workflow_run(job.job_id).pending_run_id == run_id
    url = f"/api/site-ai/llm-config/api/tasks/job-{job.job_id}"
    with TestClient(app) as client:
        if operation.startswith("cancel"):
            response = client.post(f"{url}/cancel")
            assert response.status_code == 200, response.text
            assert response.json()["state"] == "cancelled"
            assert workflow.job(job.job_id).state == "cancelled"
            assert workflow.service.get_workflow_run(job.job_id).state == "cancelled"
            assert len(calls) == 1
        else:
            response = (client.patch(url, json={"model": "chosen"}) if operation == "edit"
                        else client.post(f"{url}/retry"))
            assert response.status_code == 200, response.text
            workflow.service.reconcile()
            workflow.wait_for_workers(timeout=30)
            assert calls == [calls[0], "chosen" if operation == "edit" else calls[0]]
            detail = client.get(url).json()
            assert detail["state"] == workflow.service.get_workflow_run(job.job_id).state
            assert runner.get_run(run_id)["result"]["status"] == "succeeded"


def test_stopping_one_label_uses_its_active_runner_and_leaves_siblings_running(workflow, tmp_path):
    authoring = workflow.generator.executor.runner
    ready = {name: Event() for name in ("stop", "keep")}
    release = Event()
    parent = Event()

    class Adapter:
        def run(self, request, profile, *, cancel_event, **kwargs):
            ready[request.prompt].set()
            if request.prompt == "stop":
                assert cancel_event.wait(5)
                return AdapterResult(status="cancelled", error=ErrorInfo(category="cancelled", message="stopped"))
            assert release.wait(5)
            assert not cancel_event.is_set()
            return AdapterResult(status="succeeded", text="done")

    labels = Runner(authoring.policy_store, run_store=authoring.run_store, capacity=authoring.capacity,
                    adapter_factory=lambda name: Adapter())
    label_runtime = Runtime(SQLiteStore(tmp_path / "labels.sqlite3"), labels)
    app = FastAPI()
    app.include_router(router)
    app.state.resources = SimpleNamespace(
        session_factory=workflow.sessions, workflow=workflow.service, authoring=workflow.generator,
        topic_page_label_provider=SimpleNamespace(runner=labels, runtime=label_runtime), console_only=False,
    )
    with TestClient(app) as client, label_runtime, ThreadPoolExecutor(2) as pool:
        calls = {
            name: pool.submit(label_runtime.run, "agent.call", {"prompt": name, "scene": "auto_labels"}, cwd=tmp_path,
                              task_id=f"label-{name}", cancel_event=parent)
            for name in ready
        }
        try:
            assert all(event.wait(5) for event in ready.values())
            stopped = client.post("/api/site-ai/llm-config/api/tasks/label-stop/cancel")
            assert stopped.status_code == 200, stopped.text
            assert calls["stop"].result(timeout=5).state == "cancelled"
            assert not parent.is_set() and labels.is_active("label-keep")
        finally:
            release.set()
        assert calls["keep"].result(timeout=5).state == "succeeded"
