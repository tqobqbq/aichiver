from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event

import pytest

from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.package.tree import (
    REGULAR_FILE_MODE,
    PackageTree,
    PackageTreeEntry,
)
from aichiver.site_ai.source.candidates import CandidateScope, CandidateStore
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.workflow.delete.assets import StoredPackageDeleteAssets
from aichiver.site_ai.workflow.delete.models import (
    DeleteOutcomeIndeterminate,
    DeleteTicket,
)
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
from aichiver.site_ai.workflow.state import STATE_FENCING, WorkflowConflict
from tests.integration.site_ai.workflow.delete.support import (
    fence as _fence,
    package as _package,
    plan as _plan,
)


@dataclass(frozen=True)
class _StoredAssetCase:
    layout: PackageLayout
    repository: PackageRepository
    releases: PackageReleaseStore
    candidates: CandidateStore
    assets: StoredPackageDeleteAssets
    commit_oid: str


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
    releases = PackageReleaseStore(layout, repository)
    candidates = CandidateStore(layout.candidates)
    scope = CandidateScope(ticket.job_id, 1)
    candidates.fence_claim(
        scope,
        package_id=ticket.package_id,
        retain_reviewed=False,
    )
    workspace = candidates.create_workspace(
        scope,
        package_id=ticket.package_id,
    )
    workspace.joinpath("draft.py").write_text("candidate", encoding="utf-8")
    tree = PackageTree.from_entries(
        (
            PackageTreeEntry(
                path="router.py",
                data=b"def route(ctx, url): return object()\n",
                mode=REGULAR_FILE_MODE,
            ),
        )
    )
    prepared = repository.prepare_accepted(
        package_id=ticket.package_id,
        job_id=str(ticket.job_id),
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=True,
    )
    release = releases.materialize_prepared(prepared)
    repository.advance_accepted(prepared)
    releases.activate(release, expected_current=None)
    return _StoredAssetCase(
        layout=layout,
        repository=repository,
        releases=releases,
        candidates=candidates,
        assets=StoredPackageDeleteAssets(
            repository=repository,
            releases=releases,
            candidates=candidates,
        ),
        commit_oid=prepared.commit_oid,
    )


def test_concrete_asset_cleanup_removes_reachable_refs_and_pointer(
    database,
    tmp_path: Path,
) -> None:
    _package(database, 1)
    ticket = _fence(database, 1).ticket
    case = _stored_asset_case(tmp_path, ticket)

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
    assert case.repository.publishing_base(1, str(ticket.job_id)) is None
    assert case.repository.publishing_candidate(1, str(ticket.job_id)) is None
    assert not case.layout.candidate(str(ticket.job_id)).exists()
    assert case.releases.pointer_commit(1) == case.commit_oid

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
    assert case.repository.accepted_commit(1) is None
    assert case.releases.pointer_commit(1) is None
    assert case.layout.package_releases(1).is_dir()
    assert case.layout.release(1, case.commit_oid).is_dir()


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
    assert (
        case.repository.publishing_candidate(1, str(ticket.job_id)) == case.commit_oid
    )
    assert case.layout.candidate(str(ticket.job_id)).is_dir()
    assert case.releases.pointer_commit(1) == case.commit_oid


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
    assert case.repository.accepted_commit(1) == case.commit_oid
    assert (
        case.repository.publishing_candidate(1, str(ticket.job_id)) == case.commit_oid
    )
    assert case.layout.candidate(str(ticket.job_id)).is_dir()
    assert case.releases.pointer_commit(1) == case.commit_oid
    assert case.layout.package_releases(1).is_dir()
