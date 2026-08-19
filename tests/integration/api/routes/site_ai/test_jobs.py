from __future__ import annotations

import pytest

from sqlalchemy.orm import Session

from aichiver.api.pagination import encode_cursor

from aichiver.api.deps import db_session, global_execution_scope

from aichiver.db.models import ApexDomain, LlmJob

from aichiver.site_ai.source.candidates import CandidateScope

from aichiver.site_ai.console.service import SiteAiConsoleService

from aichiver.site_ai.package.tree import PackageTree, PackageTreeEntry


def test_select_and_cancel_only_change_coordination_rows(api) -> None:
    client, db, _console = api

    started = client.post(
        "/api/site-ai/jobs",
        json={"apex_domain_id": 1, "operation": "select", "instruction": "Build it"},
    )
    assert started.status_code == 202
    receipt = started.json()
    apex = db.get(ApexDomain, 1)
    assert receipt["state"] == "generating"
    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is True

    canceled = client.post(f"/api/site-ai/jobs/{receipt['job_id']}/cancel")
    assert canceled.status_code == 202
    assert canceled.json()["state"] == "canceling"
    assert db.get(ApexDomain, 1).site_ai_package_id == 0


def test_explicit_existing_target_cannot_bypass_llm_selection(api) -> None:
    client, db, _console = api

    response = client.post(
        "/api/site-ai/jobs",
        json={
            "apex_domain_id": 1,
            "operation": "select",
            "target_package_id": 1,
        },
    )

    assert response.status_code == 409
    apex = db.get(ApexDomain, 1)
    assert db.query(LlmJob).count() == 0
    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False


@pytest.mark.parametrize(
    "payload",
    [
        {"apex_domain_id": 1, "operation": "generate"},
        {"apex_domain_id": 1, "operation": "select", "trial_count": 3},
        {"apex_domain_id": -(1 << 31) - 1, "operation": "select"},
        {"apex_domain_id": 1 << 31, "operation": "select"},
        {"apex_domain_id": True, "operation": "select"},
        {"apex_domain_id": 1.0, "operation": "select"},
        {"apex_domain_id": "1", "operation": "select"},
        {
            "apex_domain_id": 1,
            "operation": "repair",
            "target_package_id": True,
        },
        {
            "apex_domain_id": 1,
            "operation": "repair",
            "target_package_id": 0,
        },
        {
            "apex_domain_id": 1,
            "operation": "repair",
            "target_package_id": -(1 << 31) - 1,
        },
        {
            "apex_domain_id": 1,
            "operation": "repair",
            "target_package_id": 1 << 31,
        },
        {
            "apex_domain_id": 1,
            "operation": "select",
            "instruction": "🙂" * 4097,
        },
    ],
)
def test_start_job_rejects_nonfresh_or_malformed_requests(api, payload) -> None:
    client, db, _console = api

    response = client.post("/api/site-ai/jobs", json=payload)

    assert response.status_code == 422
    assert db.query(LlmJob).count() == 0
    apex = db.get(ApexDomain, 1)
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False


@pytest.mark.parametrize("job_id", [-(1 << 31), -1, 0, (1 << 31) - 1])
def test_job_routes_accept_full_signed_path_identity(api, job_id: int) -> None:
    client, _db, _console = api

    response = client.get(f"/api/site-ai/jobs/{job_id}")

    assert response.status_code != 422


@pytest.mark.parametrize("job_id", [-(1 << 31) - 1, 1 << 31])
def test_job_routes_reject_out_of_range_path_identity(api, job_id: int) -> None:
    client, _db, _console = api

    assert client.get(f"/api/site-ai/jobs/{job_id}").status_code == 422


def test_job_and_package_cursors_accept_negative_signed_positions(api) -> None:
    client, _db, _console = api
    job_cursor = encode_cursor("site-ai-jobs", {"job_id": -1})
    package_cursor = encode_cursor(
        "site-ai-packages",
        {"package_id": -1},
        filters={"status": None},
    )

    assert (
        client.get(
            "/api/site-ai/jobs",
            params={"cursor": job_cursor},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/site-ai/packages",
            params={"cursor": package_cursor},
        ).status_code
        == 200
    )


def test_review_compare_and_swap_rejects_a_stale_digest(api) -> None:
    client, db, _console = api
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    digest = "a" * 64
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation="reuse",
        state="awaiting_review",
        candidate_digest=digest,
        claim_epoch=3,
    )
    db.add(job)
    db.commit()

    stale = client.post(
        f"/api/site-ai/jobs/{job.id}/review",
        json={
            "action": "accept",
            "expected_review_epoch": 3,
            "expected_candidate_digest": "b" * 64,
        },
    )
    modified = client.post(
        f"/api/site-ai/jobs/{job.id}/review",
        json={
            "action": "modify",
            "expected_review_epoch": 3,
            "expected_candidate_digest": digest,
            "instruction": "Handle the alternate layout",
        },
    )

    assert stale.status_code == 409
    assert modified.status_code == 202
    assert modified.json()["state"] == "generating"
    db.refresh(job)
    assert job.candidate_digest is None
    assert job.review_instruction == "Handle the alternate layout"
    assert apex.site_ai_package_id == 0
    stale_candidate = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files",
        params={"candidate_digest": digest},
    )
    assert stale_candidate.status_code == 409


def test_non_modify_review_rejects_an_ignored_instruction(api) -> None:
    client, db, _console = api
    digest = "a" * 64
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation="reuse",
        state="awaiting_review",
        candidate_digest=digest,
        claim_epoch=1,
    )
    db.add(job)
    db.commit()

    response = client.post(
        f"/api/site-ai/jobs/{job.id}/review",
        json={
            "action": "accept",
            "expected_review_epoch": 1,
            "expected_candidate_digest": digest,
            "instruction": "this must not be ignored",
        },
    )

    assert response.status_code == 409
    assert (
        response.json()["detail"] == "instruction is only valid for the modify action"
    )
    db.refresh(job)
    assert job.state == "awaiting_review"
    assert job.candidate_digest == digest


@pytest.mark.parametrize(
    "payload",
    [
        {
            "action": "accept",
            "expected_candidate_digest": "a" * 64,
        },
        {
            "action": "accept",
            "expected_review_epoch": True,
            "expected_candidate_digest": "a" * 64,
        },
        {
            "action": "approve",
            "expected_review_epoch": 1,
            "expected_candidate_digest": "a" * 64,
        },
        {
            "action": "modify",
            "expected_review_epoch": 1,
            "instruction": "🙂" * 4097,
        },
        {
            "action": "modify",
            "expected_review_epoch": 1,
            "instruction": "Refine it",
            "trial_count": 3,
        },
    ],
)
def test_review_rejects_stale_or_malformed_request_shapes(api, payload) -> None:
    client, db, _console = api

    response = client.post("/api/site-ai/jobs/1/review", json=payload)

    assert response.status_code == 422
    assert db.query(LlmJob).count() == 0


def test_job_review_exposes_durable_candidate_identity(api) -> None:
    client, db, console = api
    job, seal = _sealed_job(
        db,
        console,
        operation="create",
        entries=(PackageTreeEntry(path="router.py", mode=0o100644, data=b"pass\n"),),
        reviewed=True,
    )

    payload = client.get(f"/api/site-ai/jobs/{job.id}").json()

    assert payload["review"] == {
        "candidate_digest": seal.digest,
        "reviewed_epoch": 1,
        "matches_candidate": True,
    }
    assert payload["claim_epoch"] == 1


def test_activation_failed_offers_modify_but_not_meaningless_cancel(api) -> None:
    client, db, _console = api
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation="repair",
        state="activation_failed",
        claim_epoch=2,
    )
    db.add(job)
    db.commit()

    response = client.get(f"/api/site-ai/jobs/{job.id}")

    assert response.status_code == 200
    assert response.json()["allowed_actions"] == ["modify"]


def test_job_payload_marks_previous_review_as_superseded_during_revalidation(
    api,
) -> None:
    client, db, console = api
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation="reuse",
        state="validating",
        claim_epoch=2,
    )
    db.add(job)
    db.flush()
    old_scope = CandidateScope(job_id=job.id, claim_epoch=1)
    console.candidates.fence_claim(
        old_scope,
        package_id=1,
        retain_reviewed=False,
    )
    console.candidates.create_workspace(
        old_scope,
        package_id=1,
        source=PackageTree.from_entries(
            (PackageTreeEntry(path="router.py", mode=0o100644, data=b"old\n"),)
        ),
    )
    old_seal = console.candidates.freeze(old_scope)
    console.candidates.mark_reviewed(
        old_seal,
        claim_scope=old_scope,
    )
    new_scope = CandidateScope(job_id=job.id, claim_epoch=2)
    console.candidates.fence_claim(
        new_scope,
        package_id=1,
        retain_reviewed=True,
    )
    console.candidates.create_workspace(
        new_scope,
        package_id=1,
        source=PackageTree.from_entries(
            (PackageTreeEntry(path="router.py", mode=0o100644, data=b"new\n"),)
        ),
    )
    new_seal = console.candidates.freeze(new_scope)
    job.candidate_digest = new_seal.digest
    db.commit()

    response = client.get(f"/api/site-ai/jobs/{job.id}")

    assert response.status_code == 200
    assert response.json()["review"] == {
        "candidate_digest": old_seal.digest,
        "reviewed_epoch": 1,
        "matches_candidate": False,
    }


def test_cancel_route_holds_global_scope_without_opening_request_session(api) -> None:
    client, _db, _console = api
    started = client.post(
        "/api/site-ai/jobs",
        json={"apex_domain_id": 1, "operation": "select"},
    ).json()
    opened = 0

    def forbidden_session():
        nonlocal opened
        opened += 1
        raise AssertionError("cancel route opened an unused request Session")

    client.app.dependency_overrides[db_session] = forbidden_session
    response = client.post(f"/api/site-ai/jobs/{started['job_id']}/cancel")

    assert response.status_code == 202
    assert opened == 0


def test_review_route_opens_neither_request_session_nor_outer_global_scope(api) -> None:
    client, db, _console = api
    digest = "a" * 64
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation="reuse",
        state="awaiting_review",
        candidate_digest=digest,
        claim_epoch=1,
    )
    db.add(job)
    db.commit()
    opened = 0
    scoped = 0

    def forbidden_session():
        nonlocal opened
        opened += 1
        raise AssertionError("review route opened an unused request Session")

    def forbidden_scope():
        nonlocal scoped
        scoped += 1
        raise AssertionError("review route acquired an outer global scope")

    client.app.dependency_overrides[db_session] = forbidden_session
    client.app.dependency_overrides[global_execution_scope] = forbidden_scope
    response = client.post(
        f"/api/site-ai/jobs/{job.id}/review",
        json={
            "action": "modify",
            "expected_review_epoch": 1,
            "expected_candidate_digest": digest,
            "instruction": "Refine the candidate",
        },
    )

    assert response.status_code == 202
    assert opened == 0
    assert scoped == 0


def _sealed_job(
    db: Session,
    console: SiteAiConsoleService,
    *,
    operation: str,
    entries: tuple[PackageTreeEntry, ...],
    reviewed: bool = False,
):
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation=operation,
        state="validating",
        claim_epoch=1,
    )
    db.add(job)
    db.flush()
    scope = CandidateScope(job_id=job.id, claim_epoch=1)
    console.candidates.fence_claim(
        scope,
        package_id=1,
        retain_reviewed=False,
    )
    console.candidates.create_workspace(
        scope,
        package_id=1,
        source=PackageTree.from_entries(entries),
    )
    seal = console.candidates.freeze(scope)
    if reviewed:
        console.candidates.mark_reviewed(
            seal,
            claim_scope=scope,
        )
    job.state = "awaiting_review"
    job.candidate_digest = seal.digest
    db.commit()
    return job, seal
