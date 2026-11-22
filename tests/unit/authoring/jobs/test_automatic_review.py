from types import SimpleNamespace

import pytest

from aichiver.authoring.execution_policy import Scene, default_execution_policy
from aichiver.authoring.state import (
    ClaimToken,
    STATE_AWAITING_REVIEW,
    STATE_FAILED,
    STATE_PUBLISHING,
    STATE_SUCCEEDED,
)


def configure(workflow, *, mode="llm", maximum=3, on_limit="manual"):
    policy = default_execution_policy()
    rule = policy.scenes[Scene.INITIAL_GENERATION]
    rule.review_mode, rule.max_revision_rounds, rule.on_limit = mode, maximum, on_limit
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
    "on_limit,state", [("manual", STATE_AWAITING_REVIEW), ("stop", STATE_FAILED)]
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
    if on_limit == "manual":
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
    workflow.generator.review = lambda *args, **kwargs: SimpleNamespace(
        action="accept", reason="Looks correct"
    )
    policy.scenes[Scene.INITIAL_GENERATION].review_mode = "llm"
    workflow.reconcile()  # Register the newly required review execution.
    workflow.reconcile()  # Dispatch that LLM job.
    assert workflow.job(job.job_id).state == STATE_PUBLISHING
    assert len(workflow.generator.requests) == 1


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
    policy.scenes[Scene.REVIEW_REVISION].review_mode = "none"
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_PUBLISHING
    assert not workflow.job(job.job_id).manual_review_required


def test_one_review_decision_uses_one_saved_policy(workflow, monkeypatch):
    configure(workflow, mode="manual")
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    awaiting = workflow.job(job.job_id)
    accepting = default_execution_policy()
    accepting.scenes[Scene.INITIAL_GENERATION].review_mode = "none"
    snapshots = iter([accepting, default_execution_policy()])
    monkeypatch.setattr(workflow.service, "execution_policy", lambda: next(snapshots))

    decided = workflow.service._decide_review(
        awaiting, ClaimToken(awaiting.job_id, awaiting.claim_epoch), None, None,
    )

    assert decided.state == STATE_PUBLISHING
    assert next(snapshots).scenes[Scene.INITIAL_GENERATION].review_mode == "manual"
