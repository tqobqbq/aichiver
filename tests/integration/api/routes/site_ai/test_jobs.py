from __future__ import annotations

from pathlib import Path

import pytest

from sqlalchemy.orm import Session

from aichiver.api.pagination import encode_cursor

from aichiver.api.deps import db_session, global_execution_scope

from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage

from aichiver.site_ai.console.service import SiteAiConsoleService


FileSpec = tuple[str, int, bytes]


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


def test_review_compare_and_swap_rejects_a_stale_commit(api) -> None:
    client, db, console = api
    job, commit_oid = _committed_job(
        db,
        console,
        operation="reuse",
        claim_epoch=3,
        files=(("router.py", 0o644, b"candidate revision\n"),),
    )
    package = db.get(SiteAiPackage, 1)
    stale_commit_oid = package.current_commit_oid
    assert stale_commit_oid is not None
    assert stale_commit_oid != commit_oid

    stale = client.post(
        f"/api/site-ai/jobs/{job.id}/review",
        json={
            "action": "accept",
            "expected_review_epoch": 3,
            "expected_candidate_commit_oid": stale_commit_oid,
        },
    )
    modified = client.post(
        f"/api/site-ai/jobs/{job.id}/review",
        json={
            "action": "modify",
            "expected_review_epoch": 3,
            "expected_candidate_commit_oid": commit_oid,
            "instruction": "Handle the alternate layout",
        },
    )

    assert stale.status_code == 409
    assert modified.status_code == 202
    assert modified.json()["state"] == "generating"
    db.refresh(job)
    assert job.candidate_commit_oid == commit_oid
    assert job.review_instruction == "Handle the alternate layout"
    assert db.get(ApexDomain, 1).site_ai_package_id == 0
    retained_base = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files",
        params={"candidate_commit_oid": commit_oid},
    )
    assert retained_base.status_code == 200
    assert retained_base.json()["candidate_commit_oid"] == commit_oid
    assert [item["path"] for item in retained_base.json()["items"]] == ["router.py"]


def test_non_modify_review_rejects_an_ignored_instruction(api) -> None:
    client, db, console = api
    job, commit_oid = _committed_job(
        db,
        console,
        operation="reuse",
        files=(("router.py", 0o644, b"candidate revision\n"),),
    )

    response = client.post(
        f"/api/site-ai/jobs/{job.id}/review",
        json={
            "action": "accept",
            "expected_review_epoch": 1,
            "expected_candidate_commit_oid": commit_oid,
            "instruction": "this must not be ignored",
        },
    )

    assert response.status_code == 409
    assert (
        response.json()["detail"] == "instruction is only valid for the modify action"
    )
    db.refresh(job)
    assert job.state == "awaiting_review"
    assert job.candidate_commit_oid == commit_oid


@pytest.mark.parametrize(
    "payload",
    [
        {
            "action": "accept",
            "expected_candidate_commit_oid": "opaque-commit",
        },
        {
            "action": "accept",
            "expected_review_epoch": True,
            "expected_candidate_commit_oid": "opaque-commit",
        },
        {
            "action": "approve",
            "expected_review_epoch": 1,
            "expected_candidate_commit_oid": "opaque-commit",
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


def test_awaiting_review_payload_uses_job_commit_and_epoch(api) -> None:
    client, db, console = api
    job, commit_oid = _committed_job(
        db,
        console,
        operation="create",
        files=(("router.py", 0o644, b"pass\n"),),
    )

    payload = client.get(f"/api/site-ai/jobs/{job.id}").json()

    assert payload["state"] == "awaiting_review"
    assert payload["candidate_commit_oid"] == commit_oid
    assert payload["claim_epoch"] == 1
    assert payload["allowed_actions"] == ["accept", "cancel", "modify", "reject"]
    assert "review" not in payload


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


def test_validating_job_retains_candidate_without_review_actions(
    api,
) -> None:
    client, db, console = api
    job, commit_oid = _committed_job(
        db,
        console,
        operation="reuse",
        files=(("router.py", 0o644, b"candidate revision\n"),),
    )
    job.state = "validating"
    db.commit()

    response = client.get(f"/api/site-ai/jobs/{job.id}")

    assert response.status_code == 200
    assert response.json()["candidate_commit_oid"] == commit_oid
    assert response.json()["allowed_actions"] == ["cancel"]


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
    client, db, console = api
    job, commit_oid = _committed_job(
        db,
        console,
        operation="reuse",
        files=(("router.py", 0o644, b"candidate revision\n"),),
    )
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
            "expected_candidate_commit_oid": commit_oid,
            "instruction": "Refine the candidate",
        },
    )

    assert response.status_code == 202
    assert opened == 0
    assert scoped == 0


def _committed_job(
    db: Session,
    console: SiteAiConsoleService,
    *,
    operation: str,
    files: tuple[FileSpec, ...],
    claim_epoch: int = 1,
) -> tuple[LlmJob, str]:
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation=operation,
        # Materialize the Git commit before entering a state that requires it.
        state="generating",
        claim_epoch=claim_epoch,
    )
    db.add(job)
    db.flush()
    workspace = console.layout.candidate_workspace(str(job.id), claim_epoch)
    workspace.mkdir(parents=True)
    for relative_path, mode, content in files:
        destination = workspace.joinpath(*Path(relative_path).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        destination.chmod(mode)
    committed = console.repository.commit_candidate(
        package_id=1,
        job_id=str(job.id),
        claim_epoch=claim_epoch,
        expected_current=None,
        base_commit=None,
    )
    job.state = "awaiting_review"
    job.candidate_commit_oid = committed.commit_oid
    db.commit()
    return job, committed.commit_oid
