from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.review.proposals import (
    KnowledgeProposalConflict,
    KnowledgeProposalStore,
)
from aichiver.site_ai.console.errors import (
    ConsoleConflict,
    ConsoleInvalidRequest,
    ConsoleSnapshotUnavailable,
)
from aichiver.site_ai.console.service import SiteAiConsoleService
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.workflow.store.store import WorkflowStore
from aichiver.site_ai.workflow.proposals import KnowledgeProposalError


class _Session:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def _service(tmp_path: Path) -> SiteAiConsoleService:
    default = tmp_path / "default-package"
    default.mkdir()
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
    )
    return SiteAiConsoleService(
        knowledge_proposals=KnowledgeProposalStore(
            layout.knowledge_proposals,
            approved_root=tmp_path / "approved-knowledge",
        ),
        layout=layout,
        repository=PackageRepository(layout),
    )


def test_inspect_uses_a_transaction_bound_workflow_store_and_releases_the_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    session = _Session()
    observed: dict[str, object] = {}

    def inspect(store, workflow, identity, *, expected_manifest_sha256):
        observed.update(
            workflow=workflow,
            identity=identity,
            expected_manifest_sha256=expected_manifest_sha256,
        )
        return {"manifest_sha256": "a" * 64}

    monkeypatch.setattr(KnowledgeProposalStore, "inspect", inspect)

    result = service.inspect_knowledge_proposal(
        session,  # type: ignore[arg-type]
        job_id=7,
        apex_domain_id=11,
        candidate_commit_oid="opaque-commit",
        review_epoch=3,
        expected_manifest_sha256="b" * 64,
    )

    workflow = observed["workflow"]
    identity = observed["identity"]
    assert isinstance(workflow, WorkflowStore)
    assert workflow.db is session
    assert identity.job_id == 7
    assert identity.apex_domain_id == 11
    assert identity.candidate_commit_oid == "opaque-commit"
    assert identity.review_epoch == 3
    assert observed["expected_manifest_sha256"] == "b" * 64
    assert result == {"manifest_sha256": "a" * 64}
    assert (session.commits, session.rollbacks) == (1, 0)


def test_store_conflict_rolls_back_and_maps_to_console_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    session = _Session()

    def inspect(*_args, **_kwargs):
        raise KnowledgeProposalConflict("knowledge proposal identity is stale")

    monkeypatch.setattr(KnowledgeProposalStore, "inspect", inspect)

    with pytest.raises(ConsoleConflict, match="identity is stale"):
        service.inspect_knowledge_proposal(
            session,  # type: ignore[arg-type]
            job_id=7,
            apex_domain_id=11,
            candidate_commit_oid="opaque-commit",
            review_epoch=3,
            expected_manifest_sha256=None,
        )

    assert (session.commits, session.rollbacks) == (0, 1)


@pytest.mark.parametrize(
    "failure", [KnowledgeProposalError("corrupt"), FileNotFoundError()]
)
def test_store_snapshot_failure_is_hidden_and_releases_the_review_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    service = _service(tmp_path)
    session = _Session()

    def inspect(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(KnowledgeProposalStore, "inspect", inspect)

    with pytest.raises(ConsoleSnapshotUnavailable) as captured:
        service.inspect_knowledge_proposal(
            session,  # type: ignore[arg-type]
            job_id=7,
            apex_domain_id=11,
            candidate_commit_oid="opaque-commit",
            review_epoch=3,
            expected_manifest_sha256=None,
        )

    assert captured.value.kind == "knowledge proposal"
    assert (session.commits, session.rollbacks) == (0, 1)


def test_promotion_requires_explicit_true_attestation_before_opening_a_transaction(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    session = _Session()

    with pytest.raises(ConsoleInvalidRequest, match="attestation is required"):
        service.promote_knowledge_proposal(
            session,  # type: ignore[arg-type]
            job_id=7,
            apex_domain_id=11,
            candidate_commit_oid="opaque-commit",
            review_epoch=3,
            manifest_sha256="a" * 64,
            candidate_path="principles/candidate.md",
            candidate_sha256="b" * 64,
            approved_path="approved.md",
            reviewed_content="reviewed",
            expected_approved_sha256=None,
            reviewed_generic_attestation=False,
        )

    assert (session.commits, session.rollbacks) == (0, 0)


def test_accept_never_calls_knowledge_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Commands:
        def accept(self, job_id, *, expected_commit_oid, expected_review_epoch):
            assert (job_id, expected_commit_oid, expected_review_epoch) == (
                7,
                "opaque-commit",
                3,
            )
            return SimpleNamespace(after=SimpleNamespace(job_id=7, state="publishing"))

    service = _service(tmp_path)
    service._command_provider = _Commands
    monkeypatch.setattr(
        PackageRepository,
        "require_commit",
        lambda _repository, value: value,
    )
    monkeypatch.setattr(
        KnowledgeProposalStore,
        "promote",
        lambda *_args, **_kwargs: pytest.fail(
            "Accept must not promote candidate knowledge"
        ),
    )

    receipt = service.review_job(
        job_id=7,
        action="accept",
        expected_commit_oid="opaque-commit",
        expected_review_epoch=3,
        instruction=None,
    )

    assert receipt == {"job_id": 7, "state": "publishing"}
