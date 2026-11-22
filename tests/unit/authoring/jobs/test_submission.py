"""What the host checks between a submission and its validation, and the job queue order."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from aichiver.authoring.execution_policy import Scene, default_execution_policy
from aichiver.authoring.execution_jobs import LlmJobRepository
from aichiver.db.enums import LlmJobPhase
from aichiver.authoring.llm import LLMError, TurnMetrics
from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.authoring.state import (
    OP_CREATE, OP_REPAIR, OP_SELECT, STATE_AWAITING_REVIEW, STATE_FAILED, STATE_QUEUED, JobSnapshot,
)
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexBlacklistEntry, ApexDomain, AuthoringWorkflow, SiteAiPackage


def _drop_site_notes(workflow, monkeypatch, *, times):
    original = workflow.generator.generate
    remaining = [times]

    def generate(request):
        result = original(request)
        if remaining[0]:
            remaining[0] -= 1
            (request.workspace / "SITE_NOTES.md").unlink()
        return result

    monkeypatch.setattr(workflow.generator, "generate", generate)


def test_a_submission_without_site_notes_returns_to_the_same_session(workflow, monkeypatch):
    _drop_site_notes(workflow, monkeypatch, times=1)
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    first, second = workflow.generator.requests
    assert first.validation_feedback is None
    assert second.validation_feedback.error_type == "SubmissionError"
    assert "SITE_NOTES.md" in second.validation_feedback.message
    assert len(workflow.runtime.validations) == 1
    assert workflow.job(job.job_id).state == STATE_AWAITING_REVIEW


def test_the_same_failure_twice_fails_the_job_and_keeps_its_workspace(workflow, monkeypatch):
    _drop_site_notes(workflow, monkeypatch, times=2)
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    failed = workflow.job(job.job_id)
    assert failed.state == STATE_FAILED
    assert "SITE_NOTES.md" in failed.resolution
    assert not workflow.runtime.validations
    assert workflow.workspaces.recovery_available(job.job_id)
    assert workflow.service.resume_failed(job.job_id).state == STATE_QUEUED


def test_an_exhausted_turn_keeps_its_workspace_for_an_explicit_retry(workflow, monkeypatch):
    def timed_out(request):
        (request.workspace / "progress.txt").write_text("kept")
        raise LLMError("codex turn timed out", metrics=TurnMetrics("codex", "m", "high", 1.0, timed_out=True))

    monkeypatch.setattr(workflow.generator, "generate", timed_out)
    job = workflow.begin(repair=True)
    with pytest.raises(LLMError, match="timed out"):
        workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_FAILED
    assert workflow.workspaces.recovery_available(job.job_id)


def test_discovery_reasons_reach_the_job_and_skips_explain_themselves(workflow):
    workflow.generator.target = DiscoveryEnvelope(action="reuse", package_id=1, apex_id=None, reason="same works as package 1")
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).resolution == "Discovery: same works as package 1"
    assert workflow.generator.requests[0].discovery_reason == "same works as package 1"

    with workflow.sessions() as db:
        db.add(ApexDomain(id=2, apex_hostname="other-host.net", site_ai_package_id=0))
        db.commit()
        skipped = AuthoringJobRepository(db).begin_apex_workflow(2)
        db.commit()
    workflow.generator.target = DiscoveryEnvelope(action="skip", package_id=None, apex_id=None, reason="login wall on every path")
    workflow.service.run_once(skipped.job_id)
    final = workflow.job(skipped.job_id)
    assert final.state == "cancelled"
    assert final.resolution == "Discovery skipped: login wall on every path"


def _apexes(workflow):
    with workflow.sessions() as db:
        db.add(SiteAiPackage(id=7, current_commit_oid=workflow.initial))
        db.flush()
        db.add_all([
            ApexDomain(id=2, apex_hostname="media-host.net", site_ai_package_id=0),
            ApexDomain(id=3, apex_hostname="api-host.net", site_ai_package_id=7),
            ApexDomain(id=4, apex_hostname="banned-host.net", site_ai_package_id=0),
        ])
        db.flush()
        db.add(ApexBlacklistEntry(apex_domain_id=4))
        db.commit()


def test_submitted_apex_bindings_are_planned_from_current_routing(workflow):
    _apexes(workflow)
    workflow.generator.bind_apexes = (
        "img.media-host.net", "MEDIA-HOST.net", "new-host.net", "example.com", "api-host.net",
    )
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    planned = workflow.job(job.job_id)
    # The own apex and duplicates are dropped; subdomains map to their apex.
    with workflow.sessions() as db:
        new_apex = db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == "new-host.net"))
        assert new_apex.site_ai_package_id == 0
        new_id = new_apex.id
    assert planned.apex_bindings == sorted([
        {"apex_domain_id": 3, "from_package_id": 7},
        {"apex_domain_id": 2, "from_package_id": 0},
        {"apex_domain_id": new_id, "from_package_id": 0},
    ], key=lambda entry: entry["apex_domain_id"])
    assert planned.moves_apexes and planned.state == STATE_AWAITING_REVIEW


def test_moving_an_apex_from_another_package_needs_a_human_even_with_llm_review(workflow):
    _apexes(workflow)
    policy = default_execution_policy()
    policy.scenes[Scene.INITIAL_GENERATION].review_mode = "llm"
    workflow.service.execution_policy = lambda: policy
    reviews = []
    workflow.generator.review = lambda job, **kwargs: reviews.append(job) or SimpleNamespace(
        action="accept", reason="fine")

    workflow.generator.bind_apexes = ("api-host.net",)
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_AWAITING_REVIEW
    assert reviews == []


@pytest.mark.parametrize(("hostname", "problem"), [
    ("banned-host.net", "is blacklisted"),
    ("127.0.0.1", "not a hostname under a public suffix"),
    ("github.io", "not a hostname under a public suffix"),
    ("exa_mple.com", "not a hostname under a public suffix"),
])
def test_unbindable_apexes_return_to_the_model_before_validation(workflow, hostname, problem):
    _apexes(workflow)
    workflow.generator.bind_apexes = (hostname,)
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    feedback = workflow.generator.requests[1].validation_feedback
    assert feedback.error_type == "SubmissionError" and problem in feedback.message
    assert workflow.job(job.job_id).state == STATE_FAILED
    assert not workflow.runtime.validations


def test_package_repairs_cannot_bind_additional_apexes(workflow):
    _apexes(workflow)
    workflow.generator.bind_apexes = ("media-host.net",)
    job = workflow.begin(repair=True)
    workflow.service.run_once(job.job_id)
    assert "cannot bind additional apexes" in workflow.generator.requests[1].validation_feedback.message


def _job(job_id, operation, *, runtime_error=None, candidate=None, package=None):
    return JobSnapshot(
        job_id=job_id, apex_domain_id=1, target_package_id=package, operation=operation, state=STATE_QUEUED,
        review_instruction=None, candidate_commit_oid=candidate, claim_epoch=0, runtime_error=runtime_error,
    )


def test_llm_capacity_goes_to_runtime_repairs_then_started_candidates_then_discovery(workflow):
    jobs = [
        _job(1, OP_CREATE, package=5),
        _job(2, OP_SELECT),
        _job(3, OP_CREATE, package=6, candidate="a" * 40),
        _job(4, OP_REPAIR, package=7, runtime_error="{}"),
        _job(5, OP_SELECT),
        _job(6, OP_REPAIR, package=0, runtime_error="{}"),
        _job(7, OP_REPAIR, package=8),
    ]
    with workflow.sessions() as db:
        store = LlmJobRepository(db)
        for job in jobs:
            row = AuthoringWorkflow(id=job.job_id, conversation_id=job.job_id,
                apex_domain_id=job.job_id, target_package_id=job.target_package_id,
                operation=job.operation, state=job.state, runtime_error=job.runtime_error,
                candidate_commit_oid=job.candidate_commit_oid)
            db.add(row)
            db.flush()
            store.create(row, LlmJobPhase.DISCOVERY if job.operation == OP_SELECT else LlmJobPhase.AUTHORING)
        db.commit()
        candidates = store.page(-1, 6, 10)
        assert [job.workflow_id for job in sorted(candidates, key=lambda job: job.priority)] == [6, 4, 3, 7, 2, 5, 1]


@pytest.mark.parametrize(("state", "blocked"), [(STATE_QUEUED, False), ("generating", True)])
def test_only_an_unstarted_discovery_of_the_bound_apex_yields_to_the_binding(workflow, state, blocked):
    from sqlalchemy import update

    from aichiver.db.models import AuthoringWorkflow

    _apexes(workflow)
    with workflow.sessions() as db:
        other = AuthoringJobRepository(db).begin_apex_workflow(2)
        db.execute(update(AuthoringWorkflow).where(AuthoringWorkflow.id == other.job_id).values(state=state))
        db.commit()
    workflow.generator.bind_apexes = ("media-host.net",)
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    if blocked:
        assert "has an authoring job in progress" in workflow.generator.requests[1].validation_feedback.message
    else:
        assert workflow.job(job.job_id).apex_bindings == [
            {"apex_domain_id": 2, "from_package_id": 0},
        ]
