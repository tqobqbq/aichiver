"""What the host checks between a submission and its validation, and the job queue order."""

from __future__ import annotations


import pytest
from aichiver.authoring.execution_jobs import LlmJobRepository
from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.authoring.llm import LLMError
from aichiver.authoring.state import (
    OP_CREATE,
    OP_REPAIR,
    OP_SELECT,
    STATE_PUBLISHING,
    STATE_FAILED,
    STATE_QUEUED,
    JobSnapshot,
)
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.enums import LlmJobPhase
from aichiver.db.models import (
    ApexBlacklistEntry,
    ApexDomain,
    AuthoringWorkflow,
    SiteAiPackage,
)
from sqlalchemy import select

from migagent import RunMetrics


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
    assert workflow.job(job.job_id).state == STATE_PUBLISHING


def test_the_same_failure_twice_fails_the_job_and_keeps_its_workspace(workflow, monkeypatch):
    _drop_site_notes(workflow, monkeypatch, times=2)
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    failed = workflow.job(job.job_id)
    assert failed.state == STATE_FAILED
    assert "SITE_NOTES.md" in failed.resolution
    assert not workflow.runtime.validations
    assert workflow.workspaces.recovery_available(job.job_id)
    task = workflow.service.engine.resume(f"job-{job.job_id}")
    assert task.id == f"job-{job.job_id}" and task.state == "queued"
    assert workflow.job(job.job_id).state == STATE_QUEUED


def test_an_exhausted_turn_keeps_its_workspace_for_an_explicit_retry(workflow, monkeypatch):
    def timed_out(request):
        (request.workspace / "progress.txt").write_text("kept")
        raise LLMError(
            "codex turn timed out",
            retryable=True,
            metrics=RunMetrics(adapter="codex", model="m", effort="high", elapsed_seconds=1.0, timed_out=True),
        )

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
    assert planned.state == STATE_PUBLISHING


def test_moving_an_apex_from_another_package_publishes_automatically(workflow):
    _apexes(workflow)
    workflow.generator.bind_apexes = ("api-host.net",)
    job = workflow.begin()
    workflow.service.run_once(job.job_id)
    assert workflow.job(job.job_id).state == STATE_PUBLISHING
    with workflow.sessions() as db:
        assert db.get(ApexDomain, 3).site_ai_package_id == 7
    workflow.reconcile()
    assert workflow.job(job.job_id).state == "succeeded"
    with workflow.sessions() as db:
        assert db.get(ApexDomain, 3).site_ai_package_id == 1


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
        instruction=None, candidate_commit_oid=candidate, claim_epoch=0, runtime_error=runtime_error,
    )


def test_llm_capacity_goes_to_runtime_repairs_then_started_candidates_then_authoring_then_discovery(workflow):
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
        candidates = store.page(-1, store.queued_tail(), 10)
        assert [job.workflow_id for job in sorted(candidates, key=lambda job: job.priority)] == [6, 4, 3, 7, 1, 2, 5]


def test_repeat_automatic_repairs_yield_priority_to_new_authoring_and_keep_recent_history(workflow):
    import json

    from aichiver.authoring.generation.workflow_inputs import load_task_context
    from aichiver.authoring.state import STATE_SUCCEEDED

    with workflow.sessions() as db:
        store = LlmJobRepository(db)
        # Package 9 already had 2 succeeded automatic runtime repairs
        for idx in (1, 2):
            db.add(AuthoringWorkflow(
                id=idx, conversation_id=idx, apex_domain_id=1, target_package_id=9,
                operation=OP_REPAIR, state=STATE_SUCCEEDED, candidate_commit_oid="b" * 40,
                runtime_error=json.dumps({
                    "revision": "a" * 40,
                    "entry": "router", "function": "process_url",
                    "url": f"https://example.test/page/{idx}",
                    "type": "AssertionError", "message": f"missing entries {idx}",
                }),
                resolution=f"patched {idx}",
            ))
        # Queue: wf 3 = 3rd auto-repair on pkg 9, wf 4 = OP_CREATE on pkg 10, wf 5 = OP_SELECT, wf 6 = 1st auto-repair on pkg 11
        queued = [
            AuthoringWorkflow(
                id=3, conversation_id=3, apex_domain_id=1, target_package_id=9,
                operation=OP_REPAIR, state=STATE_QUEUED,
                runtime_error=json.dumps({"entry": "router", "function": "process_url", "type": "AssertionError", "message": "missing entries 3"}),
            ),
            AuthoringWorkflow(
                id=4, conversation_id=4, apex_domain_id=2, target_package_id=10,
                operation=OP_CREATE, state=STATE_QUEUED,
            ),
            AuthoringWorkflow(
                id=5, conversation_id=5, apex_domain_id=3, target_package_id=None,
                operation=OP_SELECT, state=STATE_QUEUED,
            ),
            AuthoringWorkflow(
                id=6, conversation_id=6, apex_domain_id=4, target_package_id=11,
                operation=OP_REPAIR, state=STATE_QUEUED,
                runtime_error=json.dumps({"entry": "router", "function": "process_url", "type": "AssertionError", "message": "first failure"}),
            ),
        ]
        for row in queued:
            db.add(row)
            db.flush()
            store.create(row, LlmJobPhase.DISCOVERY if row.operation == OP_SELECT else LlmJobPhase.AUTHORING)
        db.commit()
        candidates = store.page(-1, store.queued_tail(), 10)
        # Order: 1st repair (6) -> OP_CREATE (4) -> repeat repair #3 (3) -> OP_SELECT (5)
        assert [job.workflow_id for job in sorted(candidates, key=lambda job: job.priority)] == [6, 4, 3, 5]
        repeat_job = AuthoringJobRepository(db).get_job(3)
        first_job = AuthoringJobRepository(db).get_job(6)

    repeat_ctx = load_task_context(workflow.sessions, "topic", repeat_job)
    assert [r["workflow_id"] for r in repeat_ctx["recent_runtime_repairs"]] == [2, 1]
    assert repeat_ctx["recent_runtime_repairs"][0]["message"] == "missing entries 2"
    assert repeat_ctx["recent_runtime_repairs"][0]["failed_revision"] == "a" * 12
    assert repeat_ctx["recent_runtime_repairs"][0]["published_revision"] == "b" * 12
    first_ctx = load_task_context(workflow.sessions, "topic", first_job)
    assert "recent_runtime_repairs" not in first_ctx


def test_repeat_automatic_repair_cooldown_yields_slot_and_releases_when_due(workflow, monkeypatch):

    clock = [1000.0]
    monkeypatch.setattr("aichiver.authoring.jobs.time.monotonic", lambda: clock[0])
    service = workflow.service
    service._repair_cooldown_base = 60.0
    dispatched: list[int] = []
    monkeypatch.setattr(service, "_launch", lambda identity, lane, deadline: dispatched.append(identity))
    monkeypatch.setattr(service, "_has_capacity", lambda lane, limit: lane == "authoring")

    # Record one recent automatic repair completion on package 1
    service._record_auto_repair_completion(1, 100, clock[0])

    with workflow.sessions() as db:
        store = LlmJobRepository(db)
        repeat_wf = AuthoringWorkflow(
            id=201, conversation_id=201, apex_domain_id=1, target_package_id=1,
            operation=OP_REPAIR, state=STATE_QUEUED,
            runtime_error='{"type": "AssertionError", "message": "again"}',
        )
        other_wf = AuthoringWorkflow(
            id=202, conversation_id=202, apex_domain_id=2, target_package_id=2,
            operation=OP_CREATE, state=STATE_QUEUED,
        )
        for row in (repeat_wf, other_wf):
            db.add(row)
            db.flush()
            store.create(row, LlmJobPhase.AUTHORING)
        db.commit()

    # Immediate reconcile: pkg 1 repeat repair is deferred by 60s cooldown, pkg 2 launches immediately
    service.reconcile()
    assert dispatched == [202]
    assert 201 in service._deferred

    # Still cooling at +30s
    clock[0] += 30.0
    service.reconcile()
    assert dispatched == [202]

    # Once cooldown expires at +61s, repeat repair releases and launches
    clock[0] += 31.0
    service.reconcile()
    assert dispatched == [202, 201]
    assert 201 not in service._deferred


@pytest.mark.parametrize(("state", "blocked"), [(STATE_QUEUED, False), ("generating", True)])
def test_only_an_unstarted_discovery_of_the_bound_apex_yields_to_the_binding(workflow, state, blocked):
    from aichiver.db.models import AuthoringWorkflow
    from sqlalchemy import update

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


def test_same_binding_get_sample_uses_actual_release_and_filters_older_captures(workflow, monkeypatch):
    from dataclasses import replace
    from datetime import datetime, timedelta

    from aichiver.archive.replay import capture_lookup
    from aichiver.authoring.generation.workflow_inputs import load_task_context
    from aichiver.authoring.state import OP_CHANGE, OP_REUSE
    from aichiver.capture_identity import capture_id_seed

    previous = workflow.begin(repair=True)
    workflow.service.run_once(previous.job_id)
    workflow.service.run_once(previous.job_id)
    published = workflow.job(previous.job_id)
    assert published.state == "succeeded"
    stamp = workflow.service.engine.get(f"job-{published.job_id}").updated_at
    cutoff = datetime.fromisoformat(stamp)
    captures = [capture_id_seed(cutoff + timedelta(seconds=i), 100).capture_id for i in (3, 0, -3)]
    monkeypatch.setattr(capture_lookup, "domain_capture_ids", lambda db, **kwargs: captures)

    active = replace(published, job_id=published.job_id + 1, operation=OP_CHANGE, candidate_commit_oid=None)
    context = load_task_context(workflow.sessions, "subject", active)
    assert context["same_binding"] and context["release_workflow"] == {
        "workflow_id": previous.job_id, "updated_at": stamp, "later_get_sample": captures[:1],
    }
    cross = load_task_context(workflow.sessions, "subject", replace(active, operation=OP_REUSE))
    assert not cross["same_binding"] and "later_get_sample" not in cross["release_workflow"]
    with workflow.sessions() as db:
        db.get(SiteAiPackage, 1).current_commit_oid = "d" * 40
        db.commit()
    assert "release_workflow" not in load_task_context(workflow.sessions, "subject", active)
