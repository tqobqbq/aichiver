from types import SimpleNamespace

import pytest
from migagent import RunAwaitingHuman

from aichiver.authoring.execution_policy import Scene, default_execution_policy
from aichiver.authoring.state import (
    STATE_AWAITING_REVIEW,
    STATE_FAILED,
    STATE_PUBLISHING,
    STATE_SUCCEEDED,
)


def configure(workflow, *, mode="llm", maximum=3, on_limit="human", skip_action="accept"):
    policy = default_execution_policy()
    review_scene = policy.configuration.scenes[Scene.REVIEW.value]
    if mode == "llm":
        review_scene.profiles = ["default"]
    elif mode == "manual":
        review_scene.profiles = ["human"]
    elif mode == "none":
        review_scene.profiles = ["skip"]
        review_scene.skip_output = {"action": skip_action, "reason": "Skipped by policy."}
    policy.review_loop.max_revision_rounds = maximum
    policy.review_loop.on_limit = on_limit
    workflow.service.execution_policy = lambda: policy
    return policy


def test_no_review_still_validates_the_exact_commit_before_automatic_publication(
    workflow,
):
    configure(workflow, mode="none")
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_PUBLISHING
    assert len(workflow.runtime.validations) == 1
    assert not workflow.runtime.prepares
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_SUCCEEDED
    assert len(workflow.runtime.prepares) == 1
    assert (
        workflow.runtime.prepares[0].revision
        == workflow.runtime.validations[0].revision
    )


def test_skip_review_honors_configured_default_reject_action(workflow):
    configure(workflow, mode="none", skip_action="reject")
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "rejected"
    assert not workflow.runtime.prepares


def test_scoped_skip_runs_with_the_same_policy_as_review_admission(workflow):
    from migagent import ScenePolicy

    policy = configure(workflow, mode="manual")
    policy.configuration.scopes["authoring"] = {"review": ScenePolicy(
        profiles=["skip"], skip_output={"action": "reject", "reason": "Scope requires rejection"}
    )}
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "rejected"
    flow = workflow.service.get_workflow_run(job.job_id)
    review = next(step for step in flow.history if step.step == "review")
    saved = workflow.service.engine.runner.get_run(review.run_id)
    assert saved["result"]["structured_output"] == {"action": "reject", "reason": "Scope requires rejection"}


def test_real_fallback_review_preserves_runner_revision_and_settles_candidate(workflow):
    from migagent import AdapterResult, AgentRequest, ErrorInfo, ScenePolicy

    from aichiver.authoring.generation.terminal import ReviewEnvelope
    from aichiver.authoring.state import WorkflowConflict

    policy = configure(workflow, mode="manual")
    policy.configuration.scopes["authoring"] = {"review": ScenePolicy(profiles=["default", "human"])}
    runner = workflow.service.engine.runner
    failure = AdapterResult(status="failed", error=ErrorInfo(category="invalid_request", message="rejected by model"))
    runner.adapter_factory = lambda _name: SimpleNamespace(run=lambda *_args, **_opts: failure)

    def review(job, **kwargs):
        request = AgentRequest(
            cwd=kwargs["source"], scene="review", scope_path=["authoring"], prompt="inspect this candidate",
            output_mode="json", output_schema=ReviewEnvelope.model_json_schema(),
        )
        with runner.using_configuration(policy.configuration):
            return runner.run(request, run_id=f"review-{job.job_id}").validated_output

    workflow.generator.review = review
    started = workflow.begin()
    workflow.service.run_once(started.job_id)
    job = workflow.job(started.job_id)
    flow = workflow.service.get_workflow_run(job.job_id)
    assert flow.human_revision == 1 and flow.human_revision != job.claim_epoch
    decision = {"action": "accept", "reason": "Candidate reviewed"}
    with pytest.raises(WorkflowConflict, match="stale"):
        workflow.service.submit_human(job.job_id, revision=job.claim_epoch, expected_commit_oid="0" * 40,
                                      structured_output=decision)
    assert runner.get_run(flow.pending_run_id)["state"] == "awaiting_human"
    workflow.service.submit_human(job.job_id, revision=job.claim_epoch, expected_commit_oid=job.candidate_commit_oid,
                                  structured_output=decision, actor="reviewer")
    completed = runner.get_run(flow.pending_run_id)["result"]
    assert completed["status"] == "succeeded" and completed["structured_output"] == decision
    assert completed["attempts"][-1]["details"]["actor"] == "reviewer"
    history = workflow.service.get_workflow_run(job.job_id).history
    assert history[-1].status == "succeeded" and history[-1].run_id == flow.pending_run_id
    assert workflow.job(job.job_id).state == STATE_PUBLISHING


def test_llm_review_fallback_to_human_parks_candidate_for_manual_review(workflow):
    policy = configure(workflow, mode="llm")
    policy.configuration.scenes[Scene.REVIEW.value].profiles = ["default", "human"]

    def fallback_to_human(*args, **kwargs):
        raise RunAwaitingHuman(
            "run-1", revision=1, profile_id="human", scene="review", prompt="p", output_mode="json"
        )

    workflow.generator.review = fallback_to_human
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    final = workflow.job(job.job_id)
    assert final.state == STATE_AWAITING_REVIEW
    assert final.manual_review_required


def test_llm_revision_is_validated_and_reviewed_again_with_the_original_review_policy(
    workflow,
):
    configure(workflow)
    reviewed = []

    def review(job, **kwargs):
        reviewed.append(job)
        assert kwargs["source"].is_dir()
        return SimpleNamespace(
            action="modify" if len(reviewed) == 1 else "accept",
            reason="Fix caption extraction",
        )

    workflow.generator.review = review
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    final = workflow.job(job.job_id)
    assert final.state == STATE_PUBLISHING
    assert final.review_rounds == 1
    assert final.review_scene == "initial_generation"
    assert (
        len(reviewed)
        == len(workflow.runtime.validations)
        == len(workflow.generator.requests)
        == 2
    )
    assert reviewed[0].candidate_commit_oid != reviewed[1].candidate_commit_oid
    assert [commit for commit, _ in workflow.generator.submissions] == [
        job.candidate_commit_oid for job in reviewed
    ]
    assert workflow.generator.requests[1].job.generation_scene == "review_revision"
    assert (
        workflow.generator.requests[1].job.review_instruction
        == "Fix caption extraction"
    )


@pytest.mark.parametrize(
    "on_limit,state", [("human", STATE_AWAITING_REVIEW), ("stop", STATE_FAILED)]
)
def test_review_revision_limit_survives_reconciliation_and_has_the_configured_outcome(
    workflow, on_limit, state
):
    configure(workflow, maximum=1, on_limit=on_limit)
    reviewed = []

    def review(job, **kwargs):
        reviewed.append(job)
        return SimpleNamespace(action="modify", reason="Still needs changes")

    workflow.generator.review = review
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    final = workflow.job(job.job_id)
    assert final.state == state
    assert final.review_rounds == 1
    assert len(reviewed) == 2
    assert len(workflow.generator.requests) == 2
    if on_limit == "human":
        assert final.manual_review_required
        assert "Still needs changes" in final.resolution
        from aichiver.packages.console.service import SiteAiConsoleService

        console = SiteAiConsoleService(layout=None, exports=None, workflow=workflow.service)
        with workflow.sessions() as db:
            payload = console.list_jobs(db, before_id=None, limit=20).rows[0]
        assert payload["review_owner"] == "human" and payload["resumable"] is False
        assert payload["allowed_actions"] == ["accept", "cancel", "modify", "reject"]
        workflow.reconcile()
        assert len(reviewed) == 2
        workflow.service.accept(
            job.job_id,
            expected_commit_oid=final.candidate_commit_oid,
            expected_review_epoch=final.claim_epoch,
        )
        workflow.service.run_once(job.job_id)
        assert workflow.job(job.job_id).state == STATE_SUCCEEDED
    else:
        assert not workflow.runtime.blocked


def test_changing_policy_applies_to_an_existing_job_awaiting_review(workflow):
    policy = configure(workflow, mode="manual")
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_AWAITING_REVIEW
    pending = workflow.service.get_workflow_run(job.job_id).pending_run_id
    workflow.generator.review = lambda *args, **kwargs: SimpleNamespace(
        action="accept", reason="Looks correct"
    )
    policy.configuration.scenes[Scene.REVIEW.value].profiles = ["default"]
    workflow.reconcile()  # Register the newly required review execution.
    workflow.reconcile()  # Dispatch that LLM job.
    assert workflow.job(job.job_id).state == STATE_PUBLISHING
    assert len(workflow.generator.requests) == 1
    assert workflow.service.engine.runner.get_run(pending)["state"] == "cancelled"


def test_llm_rejection_stops_without_publishing_and_releases_the_package(workflow):
    configure(workflow)
    workflow.generator.review = lambda *args, **kwargs: SimpleNamespace(
        action="reject", reason="Wrong site design"
    )
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == "rejected"
    assert not workflow.runtime.prepares
    assert not workflow.runtime.blocked


def test_manual_review_after_a_limit_can_request_a_new_round(workflow):
    policy = configure(workflow, maximum=0)
    workflow.generator.review = lambda *args, **kwargs: SimpleNamespace(
        action="modify", reason="Fix parser"
    )
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    awaiting = workflow.job(job.job_id)
    workflow.service.modify(
        job.job_id,
        expected_commit_oid=awaiting.candidate_commit_oid,
        expected_review_epoch=awaiting.claim_epoch,
        instruction="Operator revision",
    )
    policy.configuration.scenes[Scene.REVIEW.value].profiles = ["skip"]
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_PUBLISHING
    assert not workflow.job(job.job_id).manual_review_required


def test_one_review_decision_uses_one_saved_policy(workflow, monkeypatch):
    configure(workflow, mode="manual")
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    accepting = default_execution_policy()
    accepting.configuration.scenes[Scene.REVIEW.value].profiles = ["skip"]
    snapshots = iter([accepting, accepting, default_execution_policy()])
    monkeypatch.setattr(workflow.service, "execution_policy", lambda: next(snapshots))

    workflow.service.run_once(job.job_id)

    assert workflow.job(job.job_id).state == STATE_PUBLISHING
    flow = workflow.service.get_workflow_run(job.job_id)
    assert flow is not None
    assert flow.current_step == "publish"
    assert [s["name"] for s in workflow.service.workflow_topology()["steps"]] == [
        "discovery", "generate", "validate", "review", "publish",
    ]


def test_human_discovery_pauses_in_postgres_workflow_store_and_resumes_via_submit_human(
    workflow, tmp_path, monkeypatch
):
    from migagent import (
        Configuration,
        FileRunStore,
        MemoryPolicyStore,
        Runner,
        ScenePolicy,
        default_profile,
    )

    from aichiver.authoring.generation.target_catalog import DISCOVERY_CALL
    from aichiver.authoring.state import OP_CREATE, STATE_AWAITING_HUMAN

    policy = default_execution_policy()
    policy.configuration.scenes[Scene.DISCOVERY.value].profiles = ["human"]
    policy.configuration.scenes[Scene.REVIEW.value].profiles = ["skip"]
    workflow.service.execution_policy = lambda: policy

    runner = Runner(
        MemoryPolicyStore(
            Configuration(
                profiles=[default_profile("human", id="human")],
                scenes={"discovery": ScenePolicy(profiles=["human"])},
            )
        ),
        run_store=FileRunStore(tmp_path / "runs"),
    )
    workflow.service.engine.runner = runner

    def human_discovery(job, *, deadline_monotonic=None, cancel_event=None, run_id=None):
        del deadline_monotonic, cancel_event
        rid = run_id or f"job-{job.job_id}-discovery-{job.llm_job_id}"
        existing = runner.get_run(rid)
        if existing is not None:
            from migagent import AgentRequest
            res = runner.run(
                AgentRequest.model_validate(existing["request"]),
                run_id=rid,
                output_validator=DISCOVERY_CALL.response_model.model_validate,
            )
        else:
            res = DISCOVERY_CALL.run(
                runner,
                cwd=tmp_path,
                values={"subject": "{}"},
                system_values={"design_principles": "principles"},
                run_id=rid,
            )
        return res.validated_output

    workflow.generator.select_target = human_discovery

    job = workflow.begin()
    workflow.service.run_once(job.job_id)

    paused_job = workflow.job(job.job_id)
    assert paused_job.state == STATE_AWAITING_HUMAN
    flow = workflow.service.get_workflow_run(job.job_id)
    assert flow is not None and flow.state == "awaiting_human" and flow.current_step == "discovery"
    assert flow.human_revision == 1 and flow.pending_run_id

    decision = {"action": "create", "package_id": None, "apex_id": None, "reason": "人工决定新建包"}
    store = workflow.service.workflow_store
    assert [item.id for item in store.list(workflow=flow.workflow, state="awaiting_human")] == [flow.id]
    with monkeypatch.context() as patch:
        def fail_save(_run):
            raise RuntimeError("checkpoint write interrupted")
        patch.setattr(store, "save", fail_save)
        with pytest.raises(RuntimeError, match="checkpoint write interrupted"):
            workflow.service.submit_human(job.job_id, revision=1, structured_output=decision)
    assert workflow.job(job.job_id).state == STATE_AWAITING_HUMAN
    assert store.get(flow.id).state == "awaiting_human"
    assert runner.get_run(flow.pending_run_id)["human_response"]["structured_output"] == decision
    from aichiver.authoring.state import WorkflowConflict
    with pytest.raises(WorkflowConflict, match="already recorded"):
        workflow.service.submit_human(job.job_id, revision=1, structured_output=decision | {"reason": "other"})
    resumed = workflow.service.submit_human(
        job.job_id, revision=1, structured_output=decision,
    )
    assert resumed.state == "queued"
    workflow.service.run_once(job.job_id)
    after_discovery = workflow.job(job.job_id)
    assert after_discovery.operation == OP_CREATE and after_discovery.target_package_id is not None
    assert after_discovery.state == STATE_PUBLISHING
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_SUCCEEDED
    from aichiver.db.models import AuthoringWorkflow
    with workflow.sessions.begin() as db:
        db.delete(db.get(AuthoringWorkflow, job.job_id))
    assert store.get_or_none(flow.id) is None and not store.list(workflow=flow.workflow)
