from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event

import pytest

from aichiver.site_ai.authoring.review.proposals import KnowledgeProposalStore
from aichiver.site_ai.extensions.frontend import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
    frontend_revision_token,
)
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.frontend.storage import FrontendReleaseStorage
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.source.workspaces import CandidateWorkspaceStore
from aichiver.site_ai.workflow.delete.assets import StoredPackageDeleteAssets
from aichiver.site_ai.workflow.delete.models import (
    DeleteOutcomeIndeterminate,
    DeleteTicket,
)
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
from aichiver.site_ai.workflow.proposals import KnowledgeProposalRound
from aichiver.site_ai.workflow.state import STATE_FENCING, WorkflowConflict
from tests.integration.site_ai.workflow.delete.support import (
    fence as _fence,
    package as _package,
    plan as _plan,
)


@dataclass(frozen=True, slots=True)
class _StoredAssetCase:
    layout: PackageLayout
    repository: PackageRepository
    exports: CommitExportStore
    frontend: FrontendReleaseStorage
    workspace: Path
    proposal_workspace: Path
    assets: StoredPackageDeleteAssets
    commit_oid: str
    frontend_revision: str


def _stored_asset_case(tmp_path: Path, ticket: DeleteTicket) -> _StoredAssetCase:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    workspaces = CandidateWorkspaceStore(layout)
    workspace = workspaces.prepare(
        job_id=str(ticket.job_id),
        claim_epoch=1,
        source=None,
    )
    workspace.joinpath("router.py").write_text(
        "def route(ctx, url):\n    return None\n",
        encoding="utf-8",
    )
    static = workspace / "frontend" / "dist"
    static.mkdir(parents=True)
    static.joinpath("index.html").write_text(
        f'<base href="{FRONTEND_BASE_PLACEHOLDER}">',
        encoding="utf-8",
    )
    commit = repository.commit_candidate(
        package_id=ticket.package_id,
        job_id=str(ticket.job_id),
        claim_epoch=1,
        expected_current=None,
        base_commit=None,
    ).commit_oid
    repository.retain_revision(ticket.package_id, commit)

    exports = CommitExportStore(layout, repository)
    exported = exports.materialize(
        package_id=ticket.package_id,
        commit_oid=commit,
    )
    registration = FrontendRegistrationIdentity("console", "frontend/dist")
    revision = frontend_revision_token(
        package_id=ticket.package_id,
        source_revision=commit,
        registration=registration,
    )
    frontend = FrontendReleaseStorage(
        layout.state_root / "runtime" / "frontend" / "releases"
    )
    frontend.materialize(
        package_id=ticket.package_id,
        source_root=exported.source,
        registration=registration,
        package_revision=revision,
    )

    knowledge = KnowledgeProposalStore(
        layout.knowledge_proposals,
        approved_root=project / "scripts" / "site_packages" / "knowledge",
    )
    proposal_workspace = knowledge.prepare(
        KnowledgeProposalRound(
            job_id=ticket.job_id,
            apex_domain_id=1,
            review_epoch=1,
        )
    )
    proposal_workspace.joinpath("principles").mkdir()
    proposal_workspace.joinpath("principles", "candidate.md").write_text(
        "candidate knowledge\n",
        encoding="utf-8",
    )
    return _StoredAssetCase(
        layout=layout,
        repository=repository,
        exports=exports,
        frontend=frontend,
        workspace=workspace,
        proposal_workspace=proposal_workspace,
        assets=StoredPackageDeleteAssets(
            repository=repository,
            exports=exports,
            frontend_storage=frontend,
            workspaces=workspaces,
            knowledge_proposals=knowledge,
        ),
        commit_oid=commit,
        frontend_revision=revision,
    )


def test_cleanup_preserves_current_assets_until_database_delete_commits(
    database,
    tmp_path: Path,
) -> None:
    _package(database, 1)
    ticket = _fence(database, 1).ticket
    case = _stored_asset_case(tmp_path, ticket)
    resources = case.layout.ensure_package_resources(ticket.package_id)
    state = resources / "state.bin"
    state.write_bytes(b"package-owned-runtime-state")

    def require_fencing(observed: DeleteTicket) -> None:
        with database() as db:
            assert PackageDeleteStore(db).get_delete(observed).state == STATE_FENCING

    def require_committed(observed: DeleteTicket) -> None:
        with database() as db:
            assert PackageDeleteStore(db).deletion_committed(observed)

    case.assets.discard_superseded_workflow(
        ticket,
        verify_ticket=require_fencing,
    )
    assert case.repository.job_claim_refs(ticket.job_id) == ()
    assert not case.workspace.exists()
    assert not case.proposal_workspace.exists()
    assert case.repository.revision_refs(1) == (
        (
            case.layout.revision_ref(1, case.commit_oid),
            case.commit_oid,
        ),
    )
    assert case.exports.locate(
        package_id=1,
        commit_oid=case.commit_oid,
    ).source.is_dir()
    assert case.frontend.locate(
        1,
        case.frontend_revision,
    ).root.is_dir()
    assert state.read_bytes() == b"package-owned-runtime-state"

    plan = _plan(database, ticket)
    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(),
        )

    case.assets.discard_deleted_package(
        ticket,
        verify_ticket=require_committed,
    )
    case.assets.discard_deleted_package(
        ticket,
        verify_ticket=require_committed,
    )
    assert case.repository.revision_refs(1) == ()
    assert not case.layout.package_releases(1).exists()
    assert not case.frontend.package_root(1).exists()
    assert not resources.exists()


def test_superseded_cleanup_rechecks_ticket_after_waiting_for_asset_lock(
    concurrent_database,
    tmp_path: Path,
) -> None:
    _package(concurrent_database, 1)
    ticket = _fence(concurrent_database, 1).ticket
    case = _stored_asset_case(tmp_path, ticket)
    started = Event()
    verified = Event()

    def verify_fencing(observed: DeleteTicket) -> None:
        verified.set()
        with concurrent_database() as db:
            job = PackageDeleteStore(db).get_delete(observed)
            if job.state != STATE_FENCING:
                raise WorkflowConflict("delete coordinator is no longer fencing")

    def cleanup() -> None:
        started.set()
        case.assets.discard_superseded_workflow(
            ticket,
            verify_ticket=verify_fencing,
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with package_asset_lock(case.layout, ticket.package_id):
            future = pool.submit(cleanup)
            assert started.wait(timeout=2)
            assert not verified.wait(timeout=0.1)
            _plan(concurrent_database, ticket)

        with pytest.raises(WorkflowConflict, match="no longer fencing"):
            future.result(timeout=5)

    assert verified.is_set()
    assert case.repository.job_claim_refs(ticket.job_id)
    assert case.workspace.is_dir()
    assert case.proposal_workspace.is_dir()
    assert case.repository.revision_refs(1)
    assert case.layout.package_releases(1).is_dir()
    assert case.frontend.package_root(1).is_dir()


def test_deleted_cleanup_rechecks_ticket_after_waiting_for_asset_lock(
    concurrent_database,
    tmp_path: Path,
) -> None:
    _package(concurrent_database, 1)
    ticket = _fence(concurrent_database, 1).ticket
    case = _stored_asset_case(tmp_path, ticket)
    plan = _plan(concurrent_database, ticket)
    with concurrent_database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(),
        )
    started = Event()
    verified = Event()

    def verify_committed(observed: DeleteTicket) -> None:
        verified.set()
        with concurrent_database() as db:
            if not PackageDeleteStore(db).deletion_committed(observed):
                raise WorkflowConflict("package deletion is not committed")

    def cleanup() -> None:
        started.set()
        case.assets.discard_deleted_package(
            ticket,
            verify_ticket=verify_committed,
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with package_asset_lock(case.layout, ticket.package_id):
            future = pool.submit(cleanup)
            assert started.wait(timeout=2)
            assert not verified.wait(timeout=0.1)
            _package(concurrent_database, 1)

        with pytest.raises(DeleteOutcomeIndeterminate):
            future.result(timeout=5)

    assert verified.is_set()
    assert case.repository.job_claim_refs(ticket.job_id)
    assert case.workspace.is_dir()
    assert case.proposal_workspace.is_dir()
    assert case.repository.revision_refs(1)
    assert case.layout.package_releases(1).is_dir()
    assert case.frontend.package_root(1).is_dir()
