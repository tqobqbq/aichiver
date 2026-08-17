from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import webarchiver.api.routes_site_ai as routes
from webarchiver.api.app import create_app
from webarchiver.api.deps import db_session, global_execution_scope
from webarchiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from webarchiver.site_ai.candidate_store import CandidateScope
from webarchiver.site_ai.console_service import SiteAiConsoleService
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.package_layout import PackageLayout
from webarchiver.site_ai.package_releases import PackageReleaseError
from webarchiver.site_ai.package_tree import PackageTree, PackageTreeEntry
from webarchiver.site_ai.review_workflow import ReviewWorkflow
from webarchiver.site_ai.workflow_store import WorkflowStore


class _Commands:
    def __init__(self, db: Session) -> None:
        self.db = db

    def _write(self, operation):
        try:
            result = operation()
            self.db.commit()
            return result
        except BaseException:
            self.db.rollback()
            raise

    def accept(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ):
        return self._write(
            lambda: ReviewWorkflow(WorkflowStore(self.db)).accept(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )

    def modify(
        self,
        job_id: int,
        *,
        instruction: str,
        expected_digest: str | None,
        expected_review_epoch: int,
    ):
        return self._write(
            lambda: ReviewWorkflow(WorkflowStore(self.db)).modify(
                job_id,
                instruction=instruction,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )

    def reject(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ):
        return self._write(
            lambda: ReviewWorkflow(WorkflowStore(self.db)).reject(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )

    def cancel(self, job_id: int):
        return self._write(lambda: WorkflowStore(self.db).request_user_cancel(job_id))


@pytest.fixture()
def api(tmp_path: Path, postgres_session: Session):
    db = postgres_session
    default = tmp_path / "default-package"
    default.mkdir()
    (default / "router.py").write_text("def run(ctx, request):\n    return None\n")
    (default / "lifecycle.py").write_text(
        "LIMITS = {'validation': {}, 'runtime': {}}\n"
        "def prepare(ctx):\n    pass\n"
        "def trial(ctx):\n    pass\n"
    )
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
    )
    console = SiteAiConsoleService(
        layout=layout,
        command_provider=lambda: _Commands(db),
    )
    db.add_all(
        [
            SiteAiPackage(id=0, is_active=True),
            SiteAiPackage(id=1, is_active=True),
        ]
    )
    db.flush()
    db.add(ApexDomain(id=1, apex_hostname="example.com"))
    db.flush()
    db.commit()
    app = create_app()
    app.dependency_overrides[routes._console_service] = lambda: console
    app.dependency_overrides[db_session] = lambda: db
    app.dependency_overrides[global_execution_scope] = lambda: SimpleNamespace()
    client = TestClient(app)
    try:
        yield client, db, console
    finally:
        client.close()


def test_package_list_uses_stable_keyset_and_includes_default(api) -> None:
    client, _db, _console = api

    first = client.get("/api/site-ai/packages", params={"limit": 1}).json()
    second = client.get(
        "/api/site-ai/packages",
        params={"limit": 1, "cursor": first["next_cursor"]},
    ).json()

    assert [row["id"] for row in first["items"]] == [1]
    assert [row["id"] for row in second["items"]] == [0]
    assert second["items"][0]["current_binding_count"] == 1
    assert second["next_cursor"] is None


def test_site_ai_responses_are_never_http_cached(api) -> None:
    client, _db, _console = api

    response = client.get("/api/site-ai/packages")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def test_package_status_filter_is_the_fresh_two_state_vocabulary(api) -> None:
    client, _db, _console = api

    assert (
        client.get("/api/site-ai/packages", params={"status": "active"}).status_code
        == 200
    )
    assert (
        client.get("/api/site-ai/packages", params={"status": "updating"}).status_code
        == 200
    )
    assert (
        client.get("/api/site-ai/packages", params={"status": "candidate"}).status_code
        == 422
    )


def test_default_package_browser_reads_main_project_source(api) -> None:
    client, _db, console = api

    files = client.get("/api/site-ai/packages/0/files")
    router = client.get("/api/site-ai/packages/0/files/router.py")

    assert files.status_code == 200
    assert [item["path"] for item in files.json()["items"]] == [
        "lifecycle.py",
        "router.py",
    ]
    assert router.status_code == 200
    assert router.json()["encoding"] == "utf-8"
    assert (
        router.json()["content"]
        == (console.layout.default_package_root / "router.py").read_text()
    )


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
    "apex_domain_id",
    [-(1 << 31), -1, 0, (1 << 31) - 1],
)
def test_start_job_request_accepts_the_full_signed_int32_apex_range(
    apex_domain_id: int,
) -> None:
    request = routes.StartJobRequest.model_validate(
        {"apex_domain_id": apex_domain_id, "operation": "select"}
    )

    assert request.apex_domain_id == apex_domain_id


@pytest.mark.parametrize(
    "apex_domain_id",
    [-(1 << 31) - 1, 1 << 31, True, 1.0, "1"],
)
def test_start_job_request_rejects_non_signed_int32_apex_values(
    apex_domain_id: object,
) -> None:
    with pytest.raises(ValueError):
        routes.StartJobRequest.model_validate(
            {"apex_domain_id": apex_domain_id, "operation": "select"}
        )


@pytest.mark.parametrize(
    "package_id",
    [-(1 << 31), -1, 1, (1 << 31) - 1],
)
def test_start_job_request_accepts_full_nonzero_package_range(
    package_id: int,
) -> None:
    request = routes.StartJobRequest.model_validate(
        {
            "apex_domain_id": 1,
            "operation": "repair",
            "target_package_id": package_id,
        }
    )

    assert request.target_package_id == package_id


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


@pytest.mark.parametrize("package_id", [-(1 << 31), -1, 0, (1 << 31) - 1])
def test_package_routes_accept_full_signed_path_identity(
    api,
    package_id: int,
) -> None:
    client, _db, _console = api

    response = client.get(f"/api/site-ai/packages/{package_id}")

    assert response.status_code != 422


def test_job_and_package_cursors_accept_negative_signed_positions(api) -> None:
    client, _db, _console = api
    job_cursor = routes.encode_cursor("site-ai-jobs", {"job_id": -1})
    package_cursor = routes.encode_cursor(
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


def test_candidate_browser_reads_only_the_sealed_digest(api) -> None:
    client, db, console = api
    apex = db.get(ApexDomain, 1)
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation="reuse",
        state="validating",
        claim_epoch=1,
    )
    db.add(job)
    db.commit()
    scope = CandidateScope(job_id=job.id, claim_epoch=1)
    console.candidates.create_workspace(
        scope,
        package_id=1,
        source=PackageTree.from_entries(
            (
                PackageTreeEntry(
                    path="router.py",
                    mode=0o100644,
                    data=b"def run(ctx, request):\n    return {'ok': True}\n",
                ),
                PackageTreeEntry(
                    path="lifecycle.py",
                    mode=0o100644,
                    data=b"def prepare(ctx): pass\ndef trial(ctx): pass\n",
                ),
            )
        ),
    )
    seal = console.candidates.freeze(scope)
    job.state = "awaiting_review"
    job.candidate_digest = seal.digest
    db.commit()

    files = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files",
        params={"candidate_digest": seal.digest},
    ).json()
    content = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/files/router.py",
        params={"candidate_digest": seal.digest},
    ).json()

    assert [row["path"] for row in files["items"]] == [
        "lifecycle.py",
        "router.py",
    ]
    assert all(
        set(row) == {"executable", "path", "sha256", "size", "type"}
        for row in files["items"]
    )
    assert files["tree_digest"] == seal.digest
    assert content["content"].endswith("return {'ok': True}\n")
    assert content["encoding"] == "utf-8"
    assert content["has_more"] is False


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


def test_create_diff_is_empty_based_digest_bound_and_fully_pageable(api) -> None:
    client, db, console = api
    binary = b"\x00\xffcandidate-binary\x00"
    job, seal = _sealed_job(
        db,
        console,
        operation="create",
        entries=(
            PackageTreeEntry(
                path="router.py",
                mode=0o100644,
                data=(b"def run(ctx, request):\n    return request\n" * 8),
            ),
            PackageTreeEntry(path="payload.bin", mode=0o100644, data=binary),
        ),
    )

    pages: list[dict[str, object]] = []
    offset = 0
    while True:
        response = client.get(
            f"/api/site-ai/jobs/{job.id}/candidate/diff",
            params={
                "candidate_digest": seal.digest,
                "offset": offset,
                "limit": 23,
            },
        )
        assert response.status_code == 200
        page = response.json()
        pages.append(page)
        if not page["has_more"]:
            break
        offset = page["next_offset"]

    content = "".join(str(page["content"]) for page in pages).encode("utf-8")
    assert pages[0]["base_digest"] == PackageTree.from_entries(()).digest
    assert pages[0]["candidate_digest"] == seal.digest
    assert len(content) == pages[0]["total_bytes"]
    assert hashlib.sha256(content).hexdigest() == pages[0]["sha256"]
    assert all(page["sha256"] == pages[0]["sha256"] for page in pages)
    assert b"--- /dev/null" in content
    assert base64.b64encode(binary) in content

    stale = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/diff",
        params={"candidate_digest": "f" * 64},
    )
    assert stale.status_code == 409


def test_diff_preserves_empty_files_modes_and_missing_final_newlines(api) -> None:
    client, db, console = api
    job, seal = _sealed_job(
        db,
        console,
        operation="create",
        entries=(
            PackageTreeEntry(path="empty.txt", mode=0o100755, data=b""),
            PackageTreeEntry(path="line\nbreak.py", mode=0o100644, data=b"pass\n"),
            PackageTreeEntry(path="one.txt", mode=0o100644, data=b"one"),
            PackageTreeEntry(path="two.txt", mode=0o100644, data=b"two"),
        ),
    )

    response = client.get(
        f"/api/site-ai/jobs/{job.id}/candidate/diff",
        params={"candidate_digest": seal.digest},
    )

    assert response.status_code == 200
    content = response.json()["content"]
    assert "--- /dev/null\n+++ b/empty.txt\n" in content
    assert "mode empty.txt: absent -> 100755\n" in content
    assert "+one\n\\ No newline at end of file\n" in content
    assert "+two\n\\ No newline at end of file\n" in content
    assert "+one--- /dev/null" not in content
    assert '+++ "b/line\\nbreak.py"\n' in content
    assert "+++ b/line\nbreak.py\n" not in content


def test_candidate_files_are_hash_listed_and_losslessly_range_pageable(api) -> None:
    client, db, console = api
    text = "π🙂candidate\n".encode()
    binary = b"\x00\xff\x01binary\x00tail"
    entries = (
        PackageTreeEntry(path="a.txt", mode=0o100644, data=text),
        PackageTreeEntry(path="b.bin", mode=0o100755, data=binary),
        PackageTreeEntry(path="c.txt", mode=0o100644, data=b"complete\n"),
    )
    job, seal = _sealed_job(db, console, operation="create", entries=entries)

    summaries: list[dict[str, object]] = []
    offset = 0
    while True:
        page = client.get(
            f"/api/site-ai/jobs/{job.id}/candidate/files",
            params={
                "candidate_digest": seal.digest,
                "offset": offset,
                "limit": 1,
            },
        ).json()
        summaries.extend(page["items"])
        if not page["has_more"]:
            break
        offset = page["next_offset"]

    assert [(row["path"], row["type"]) for row in summaries] == [
        ("a.txt", "text"),
        ("b.bin", "bytes"),
        ("c.txt", "text"),
    ]
    assert [row["sha256"] for row in summaries] == [
        hashlib.sha256(entry.data).hexdigest() for entry in entries
    ]
    assert _read_file_pages(client, job.id, seal.digest, "a.txt") == text
    assert _read_file_pages(client, job.id, seal.digest, "b.bin") == binary


def test_job_review_exposes_durable_frozen_validation_and_runtime_limits(api) -> None:
    client, db, console = api
    limits = LifecycleLimits(
        validation={"wall_seconds": 11, "memory_bytes": 101},
        runtime={"wall_seconds": 22, "memory_bytes": 202},
    )
    job, seal = _sealed_job(
        db,
        console,
        operation="create",
        entries=(PackageTreeEntry(path="router.py", mode=0o100644, data=b"pass\n"),),
        reviewed_limits=limits,
    )

    payload = client.get(f"/api/site-ai/jobs/{job.id}").json()

    assert payload["review"] == {
        "candidate_digest": seal.digest,
        "reviewed_epoch": 1,
        "matches_candidate": True,
        "effective_limits": limits.as_dict(),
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
    limits = LifecycleLimits(
        validation={"wall_seconds": 1}, runtime={"wall_seconds": 2}
    )
    console.candidates.mark_reviewed(
        old_seal,
        claim_scope=old_scope,
        effective_limits=limits,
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
        "effective_limits": limits.as_dict(),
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


def test_delete_endpoint_durably_fences_and_returns_async_receipt(api) -> None:
    client, db, _console = api
    apex = db.get(ApexDomain, 1)
    apex.site_ai_package_id = 1
    db.commit()

    response = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": {"1": 0}},
    )

    assert response.status_code == 202
    receipt = response.json()
    assert receipt["state"] == "fencing"
    package = db.get(SiteAiPackage, 1)
    job = db.get(LlmJob, receipt["job_id"])
    db.refresh(apex)
    assert package.is_active is False
    assert job.operation == "delete"
    assert job.review_instruction == '{"1":0}'
    assert apex.site_ai_package_id == 1
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False


def test_delete_endpoint_is_idempotent_and_can_refine_fencing_intent(api) -> None:
    client, db, _console = api
    db.add(SiteAiPackage(id=2, is_active=True))
    db.get(ApexDomain, 1).site_ai_package_id = 1
    db.commit()

    first = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": {}},
    )
    second = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": {"1": 2}},
    )

    assert first.status_code == 202
    assert second.status_code == 202
    assert second.json()["job_id"] == first.json()["job_id"]
    assert db.query(LlmJob).count() == 1
    assert db.get(LlmJob, first.json()["job_id"]).review_instruction == '{"1":2}'


@pytest.mark.parametrize(
    "apex_domain_id",
    [-(1 << 31), -1, 0, (1 << 31) - 1],
)
def test_delete_replacement_map_accepts_the_full_signed_int32_apex_range(
    apex_domain_id: int,
) -> None:
    request = routes.DeletePackageRequest.model_validate(
        {"replacements": {str(apex_domain_id): 0}}
    )

    assert request.replacements == {apex_domain_id: 0}


@pytest.mark.parametrize(
    "package_id",
    [-(1 << 31), -1, 0, (1 << 31) - 1],
)
def test_delete_replacement_map_accepts_the_full_signed_package_range(
    package_id: int,
) -> None:
    request = routes.DeletePackageRequest.model_validate(
        {"replacements": {"1": package_id}}
    )

    assert request.replacements == {1: package_id}


@pytest.mark.parametrize(
    "apex_domain_id",
    [
        -(1 << 31) - 1,
        1 << 31,
        True,
        1.0,
        str(-(1 << 31) - 1),
        str(1 << 31),
        "01",
        "+1",
        "-0",
        "true",
    ],
)
def test_delete_replacement_map_rejects_non_signed_int32_apex_values(
    apex_domain_id: object,
) -> None:
    with pytest.raises(ValueError):
        routes.DeletePackageRequest.model_validate(
            {"replacements": {apex_domain_id: 0}}
        )


def test_delete_endpoint_rejects_default_missing_and_invalid_targets(api) -> None:
    client, db, _console = api

    immutable = client.post(
        "/api/site-ai/packages/0/delete",
        json={"replacements": {}},
    )
    missing = client.post(
        "/api/site-ai/packages/99/delete",
        json={"replacements": {}},
    )
    self_replacement = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": {"1": 1}},
    )

    assert immutable.status_code == 409
    assert missing.status_code == 404
    assert self_replacement.status_code == 409
    assert db.get(SiteAiPackage, 0).is_active is True
    assert db.get(SiteAiPackage, 1).is_active is True
    assert db.query(LlmJob).count() == 0


@pytest.mark.parametrize(
    "replacements",
    [
        {str(-(1 << 31) - 1): 0},
        {str(1 << 31): 0},
        {"01": 0},
        {"true": 0},
        {"1": -(1 << 31) - 1},
        {"1": 1 << 31},
        {"1": True},
    ],
)
def test_delete_replacement_map_is_strictly_typed(api, replacements) -> None:
    client, db, _console = api

    response = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": replacements},
    )

    assert response.status_code == 422
    assert db.query(LlmJob).count() == 0
    assert db.get(SiteAiPackage, 1).is_active is True


def test_snapshot_failures_do_not_expose_internal_paths(api, monkeypatch) -> None:
    client, _db, console = api

    def fail(_package_id: int):
        raise PackageReleaseError(
            "runtime metadata is missing: /srv/private/site-ai/releases/secret.json"
        )

    monkeypatch.setattr(console, "_package_tree", fail)

    response = client.get("/api/site-ai/packages/0/files")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Site-AI package snapshot is unavailable or inconsistent"
    )
    assert "/srv/private" not in response.text


@pytest.mark.parametrize(
    "relative_path",
    ["../secret", "/absolute", "nested\\secret", "./router.py"],
)
def test_package_browser_rejects_noncanonical_paths(api, relative_path) -> None:
    _client, db, console = api

    with pytest.raises(ValueError, match="^package file path is invalid$"):
        console.package_file(
            db,
            package_id=0,
            relative_path=relative_path,
            offset=0,
            limit=64,
        )


def _sealed_job(
    db: Session,
    console: SiteAiConsoleService,
    *,
    operation: str,
    entries: tuple[PackageTreeEntry, ...],
    reviewed_limits: LifecycleLimits | None = None,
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
    if reviewed_limits is not None:
        console.candidates.mark_reviewed(
            seal,
            claim_scope=scope,
            effective_limits=reviewed_limits,
        )
    job.state = "awaiting_review"
    job.candidate_digest = seal.digest
    db.commit()
    return job, seal


def _read_file_pages(
    client: TestClient,
    job_id: int,
    digest: str,
    path: str,
) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        response = client.get(
            f"/api/site-ai/jobs/{job_id}/candidate/files/{path}",
            params={
                "candidate_digest": digest,
                "offset": offset,
                "limit": 4,
            },
        )
        assert response.status_code == 200
        page = response.json()
        chunks.append(
            str(page["content"]).encode("utf-8")
            if page["encoding"] == "utf-8"
            else base64.b64decode(page["content"], validate=True)
        )
        if not page["has_more"]:
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    return b"".join(chunks)
