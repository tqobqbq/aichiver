from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.pagination import encode_cursor
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, AuthoringWorkflow
from aichiver.packages.console.contracts import (
    MAX_CONTENT_PAGE_BYTES,
    MAX_FILE_LIST_PAGE,
)
from aichiver.packages.console.service import SiteAiConsoleService
from tests.helpers.authoring import job_with_conversation
from tests.helpers.routing import route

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
    assert receipt["state"] == "queued"
    assert apex.site_ai_package_id == 0
    assert route(apex).pending_package_id is None
    assert route(apex).binding_pending is True

    canceled = client.post(f"/api/site-ai/jobs/{receipt['job_id']}/cancel")
    assert canceled.status_code == 202
    assert canceled.json()["state"] == "cancelled"
    db.expire_all()
    assert db.get(ApexDomain, 1).site_ai_package_id == 0
    assert route(db.get(ApexDomain, 1)).binding_pending is False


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

    assert response.status_code == 422
    apex = db.get(ApexDomain, 1)
    assert db.query(AuthoringWorkflow).count() == 0
    assert apex.site_ai_package_id == 0
    assert route(apex).pending_package_id is None
    assert route(apex).binding_pending is False


@pytest.mark.parametrize(
    "payload",
    [
        {"apex_domain_id": 1, "operation": "generate"},
        {"apex_domain_id": 1, "operation": "repair"},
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
    assert db.query(AuthoringWorkflow).count() == 0
    apex = db.get(ApexDomain, 1)
    assert route(apex).pending_package_id is None
    assert route(apex).binding_pending is False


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
    job_cursor = encode_cursor("site-ai-jobs", {"job_id": -1}, filters={"q": "", "match": "exact", "state": None, "search_by": "job"})
    package_cursor = encode_cursor("site-ai-packages", {"package_id": -1}, filters={"q": "", "match": "exact"})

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


@pytest.mark.parametrize("cursor", [
    "invalid",
    encode_cursor("site-ai-packages", {"package_id": 1}),
    encode_cursor("site-ai-jobs", {"job_id": True}),
])
def test_jobs_cursor_errors_use_the_central_http_envelope(api, cursor) -> None:
    client, _db, _console = api
    response = client.get("/api/site-ai/jobs", params={"cursor": cursor})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail == {
        "status": "error", "error_kind": "validation_error",
        "reason": "invalid_cursor", "next_action": "fix_request", "message": detail["message"],
    }
    assert "cursor" in detail["message"]


def test_jobs_polling_pages_omit_diagnostics_but_detail_retains_them(api) -> None:
    client, db, _console = api
    evidence = {"type": "RuntimeError", "message": "source failed", "traceback": "retained frame"}
    rows = [job_with_conversation(db,
        apex_domain_id=1, target_package_id=1, operation="repair", state="failed",
        runtime_error=json.dumps(evidence), resolution=f"failure {index}", claim_epoch=1,
    ) for index in range(3)]
    db.add_all(rows)
    db.commit()

    first = client.get("/api/site-ai/jobs", params={"limit": 2}).json()
    assert first["has_more"] and first["next_cursor"] is not None
    second = client.get("/api/site-ai/jobs", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert not second["has_more"] and second["next_cursor"] is None
    listed = first["items"] + second["items"]
    assert [row["job_id"] for row in listed] == sorted((row.id for row in rows), reverse=True)
    for row in listed:
        assert "runtime_error" not in row
        detail = client.get(f"/api/site-ai/jobs/{row['job_id']}").json()
        assert detail == {**row, "runtime_error": evidence, "candidate_evidence": {"submission": None, "validation": None}}
    db.expire_all()
    assert all(json.loads(db.get(AuthoringWorkflow, row.id).runtime_error) == evidence for row in rows)


def test_job_bindings_store_ids_and_project_registered_names_for_list_and_detail(api) -> None:
    client, db, _console = api
    db.add(ApexDomain(id=2, apex_hostname="related.example"))
    bindings = [{"apex_domain_id": 2, "from_package_id": 0}]
    rows = [job_with_conversation(db,
        apex_domain_id=1, target_package_id=1, operation="reuse", state="failed",
        claim_epoch=1, apex_bindings=bindings,
    ) for _ in range(2)]
    db.add_all(rows)
    db.commit()

    listed = client.get("/api/site-ai/jobs").json()["items"]
    expected = [{"apex_domain_id": 2, "apex_hostname": "related.example", "from_package_id": 0}]
    assert len(listed) == 2
    for item in listed:
        assert item["apex_bindings"] == expected
        assert client.get(f"/api/site-ai/jobs/{item['job_id']}").json()["apex_bindings"] == expected
        db.refresh(db.get(AuthoringWorkflow, item["job_id"]))
        assert db.get(AuthoringWorkflow, item["job_id"]).apex_bindings == bindings


@pytest.mark.parametrize("suffix,params", [
    ("files", {"limit": 0}),
    ("files", {"limit": MAX_FILE_LIST_PAGE + 1}),
    ("files/router.py", {"limit": 3}),
    ("files/router.py", {"limit": MAX_CONTENT_PAGE_BYTES + 1}),
    ("diff", {"limit": 3}),
    ("diff", {"limit": MAX_CONTENT_PAGE_BYTES + 1}),
    ("diff", {"offset": -1}),
])
def test_candidate_page_shape_is_rejected_before_source_lookup(api, suffix, params) -> None:
    client, db, _console = api
    response = client.get(
        f"/api/site-ai/jobs/1/candidate/{suffix}",
        params={"candidate_commit_oid": "a" * 40, **params},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][0] == "query"
    assert db.query(AuthoringWorkflow).count() == 0


def test_publishing_payload_uses_job_commit_and_epoch(api) -> None:
    client, db, console = api
    job, commit_oid = _committed_job(
        db,
        console,
        operation="create",
        files=(("router.py", 0o644, b"pass\n"),),
    )

    payload = client.get(f"/api/site-ai/jobs/{job.id}").json()

    assert payload["state"] == "publishing"
    assert payload["candidate_commit_oid"] == commit_oid
    assert payload["claim_epoch"] == 1
    assert payload["allowed_actions"] == []
    assert "review_owner" not in payload and payload["resumable"] is False
    listing = client.get("/api/site-ai/jobs").json()["items"][0]
    assert "runtime_error" not in listing
    assert payload == {**listing, "runtime_error": None, "candidate_evidence": {"submission": None, "validation": None}}
    assert "review" not in payload


def _failed_repair(db, console):
    def unavailable(request):
        raise ConnectionError("provider unavailable")

    workflow = console.workflow
    workflow.generator.generation_conversation = lambda *a, **kw: nullcontext()
    workflow.generator.generate = unavailable
    job = AuthoringJobRepository(db).begin_repair(None, 1)
    db.commit()
    with pytest.raises(ConnectionError, match="provider unavailable"):
        workflow.run_once(job.job_id)
    db.expire_all()
    assert workflow.get_workflow_run(job.job_id).state == "failed"
    return job.job_id


def test_failed_job_offers_restart_and_cancel(api) -> None:
    client, db, console = api
    job_id = _failed_repair(db, console)
    response = client.get(f"/api/site-ai/jobs/{job_id}")
    assert response.status_code == 200
    assert response.json()["allowed_actions"] == ["cancel", "resume"]
    cancelled = client.post(f"/api/site-ai/jobs/{job_id}/cancel")
    assert cancelled.status_code == 202 and cancelled.json()["state"] == "cancelled"
    assert console.workflow.get_workflow_run(job_id).state == "cancelled"
    assert client.post(f"/api/site-ai/jobs/{job_id}/resume").status_code == 409


def test_only_a_committed_replacement_cancels_the_failed_package_writer(api):
    client, db, console = api
    job_id = _failed_repair(db, console)
    store = AuthoringJobRepository(db)
    workspaces = console.workflow.workspaces
    workspaces.mark_recovery(job_id)

    with db.begin_nested():
        store.begin_repair(None, 1)
        assert store.get_job(job_id).state == "cancelled"
    db.rollback()
    assert store.get_job(job_id).state == "failed"
    assert workspaces.recovery_available(job_id)

    store.begin_repair(None, 1)
    db.commit()
    assert store.get_job(job_id).state == "cancelled"
    assert store.get_job(job_id).resolution == "ConnectionError: provider unavailable"
    assert not workspaces.recovery_available(job_id)
    assert client.post(f"/api/site-ai/jobs/{job_id}/resume").status_code == 409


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


def test_cancel_route_uses_workflow_owned_transaction(api) -> None:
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


def _committed_job(
    db: Session,
    console: SiteAiConsoleService,
    *,
    operation: str,
    files: tuple[FileSpec, ...],
    claim_epoch: int = 1,
) -> tuple[AuthoringWorkflow, str]:
    db.get(ApexDomain, 1)
    job = job_with_conversation(db,
        apex_domain_id=1,
        target_package_id=1,
        operation=operation,
        # Materialize the Git commit before entering a state that requires it.
        state="generating",
        claim_epoch=claim_epoch,
    )
    db.add(job)
    db.flush()
    workspace = console.layout.candidate_workspace(job.id)
    workspace.mkdir(parents=True)
    for relative_path, mode, content in files:
        destination = workspace.joinpath(*Path(relative_path).parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        destination.chmod(mode)
    committed = console.exports.repository.commit_candidate(
        job_id=job.id,
        claim_epoch=claim_epoch,
        base_commit=None,
    )
    job.state = "publishing"
    job.candidate_commit_oid = committed
    db.commit()
    return job, committed


def test_job_search_filters_before_paging_and_binds_the_cursor(api):
    client, db, _console = api
    db.add_all([
        job_with_conversation(db, id=80, apex_domain_id=1, target_package_id=1, operation="repair", state="failed"),
        job_with_conversation(db, id=81, apex_domain_id=1, target_package_id=1, operation="repair", state="succeeded"),
    ])
    db.commit()
    exact = client.get("/api/site-ai/jobs", params={"q": "80"}).json()
    assert [row["job_id"] for row in exact["items"]] == [80]
    filtered = client.get("/api/site-ai/jobs", params={"q": "1", "search_by": "package", "state": "failed"}).json()
    assert [row["job_id"] for row in filtered["items"]] == [80]
    first = client.get("/api/site-ai/jobs", params={"limit": 1}).json()
    jumped = client.get("/api/site-ai/jobs", params={"limit": 1, "offset": 1}).json()
    following = client.get("/api/site-ai/jobs", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert jumped["items"] == following["items"]
    assert client.get("/api/site-ai/jobs", params={"cursor": first["next_cursor"], "state": "failed"}).status_code == 400
