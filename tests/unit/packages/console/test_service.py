from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.authoring.state import WorkflowConflict
from aichiver.db.models import AuthoringWorkflow
from aichiver.packages.console.queries import RowPage
from aichiver.packages.console.service import SiteAiConsoleService
from aichiver.packages.layout import PackageLayout


def test_package_zero_is_read_live_until_first_publication(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("aichiver.packages.console.queries.require_package", lambda *args: SimpleNamespace(current_commit_oid=None))
    default = tmp_path / "default-package"
    default.mkdir()
    (default / "router.py").write_text("def select(url, function_name, kwargs):\n    return None\n")
    console = SiteAiConsoleService(
        layout=PackageLayout(tmp_path / "state", default), exports=None, workflow=None,  # type: ignore[arg-type]
    )

    page = console.package_file(None, package_id=0, relative_path="router.py", offset=0, limit=64)  # type: ignore[arg-type]
    listing = console.package_files(None, package_id=0, offset=0, limit=10)  # type: ignore[arg-type]

    assert page["current_commit_oid"] is None
    assert page["content"] == "def select(url, function_name, kwargs):\n    return None\n"
    assert listing["current_commit_oid"] is None
    assert [row["path"] for row in listing["items"]] == ["router.py"]  # type: ignore[union-attr]


def test_package_zero_reads_published_source_after_activation(tmp_path: Path, monkeypatch) -> None:
    default = tmp_path / "deployment"
    default.mkdir()
    default.joinpath("router.py").write_text("old deployment")
    published = tmp_path / "published"
    published.mkdir()
    published.joinpath("router.py").write_text("reviewed repair")
    commit = "a" * 40
    monkeypatch.setattr("aichiver.packages.console.queries.require_package",
                        lambda *args: SimpleNamespace(current_commit_oid=commit))
    calls = []
    def materialize(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(source=published)
    console = SiteAiConsoleService(layout=PackageLayout(tmp_path / "state", default),
                                   exports=SimpleNamespace(materialize=materialize), workflow=None)
    page = console.package_file(None, package_id=0, relative_path="router.py", offset=0, limit=64)
    assert page["content"] == "reviewed repair"
    assert page["current_commit_oid"] == commit
    assert calls == [{"package_id": 0, "commit_oid": commit}]


def test_jobs_page_uses_one_live_policy_and_keeps_query_pagination(monkeypatch) -> None:
    rows = [AuthoringWorkflow(
        id=job_id, operation="reuse", state="awaiting_review", target_package_id=job_id,
        candidate_commit_oid="a" * 40, claim_epoch=1, runtime_error='{"type":"RuntimeError"}',
        generation_scene="initial_generation", review_rounds=0, manual_review_required=False,
        apex_bindings=[{"apex_domain_id": 7, "from_package_id": 0}],
    ) for job_id in (2, 1)]
    policy = default_execution_policy()
    reads, reviews = [], []

    def execution_policy():
        reads.append(policy)
        return policy

    def automatic_review(job, observed_policy):
        assert observed_policy is policy
        reviews.append(job.job_id)
        return True

    def list_rows(db, *, before_id, limit, state=None, **filters):
        assert before_id == 3 and limit == 2
        return RowPage(rows=rows, has_more=True, next_id=1)

    monkeypatch.setattr("aichiver.packages.console.queries.list_job_rows", list_rows)
    domain_reads = []
    def names(db, identities):
        domain_reads.append(tuple(identities))
        return {7: "related.example"}
    monkeypatch.setattr("aichiver.packages.console.service.apex_hostnames", names)
    console = SiteAiConsoleService(layout=None, exports=None, workflow=SimpleNamespace(
        execution_policy=execution_policy, automatic_review=automatic_review, resumable=lambda job: False,
    ))
    page = console.list_jobs(None, before_id=3, limit=2)

    assert isinstance(page, RowPage)
    assert page.has_more and page.next_id == 1
    assert reads == [policy] and reviews == [2, 1]
    assert domain_reads == [(7, 7)]
    assert [row["job_id"] for row in page.rows] == [2, 1]
    for row in page.rows:
        assert "runtime_error" not in row
        assert row["review_owner"] == "automatic"
        assert row["allowed_actions"] == ["cancel"]
        assert row["apex_bindings"] == [{
            "apex_domain_id": 7, "apex_hostname": "related.example", "from_package_id": 0,
        }]


@pytest.mark.parametrize("entry", ["candidate_files", "candidate_file", "candidate_diff"])
@pytest.mark.parametrize("candidate,target", [("b" * 40, 1), ("a" * 40, None)])
def test_candidate_readers_share_the_exact_commit_and_package_gate(monkeypatch, entry, candidate, target):
    monkeypatch.setattr("aichiver.packages.console.queries.require_job", lambda *_: SimpleNamespace(
        candidate_commit_oid=candidate, target_package_id=target,
    ))
    console = SiteAiConsoleService(layout=None, exports=None, workflow=None)
    options = {"relative_path": "router.py"} if entry == "candidate_file" else {}
    with pytest.raises(WorkflowConflict, match="^candidate commit changed; reload the review$"):
        getattr(console, entry)(None, job_id=1, expected_commit_oid="a" * 40, offset=0, limit=4, **options)
