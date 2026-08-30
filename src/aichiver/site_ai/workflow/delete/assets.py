"""Idempotent filesystem and Git cleanup for the package-delete saga."""

from __future__ import annotations

from typing import Callable

from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.runtime.frontend.storage import FrontendReleaseStorage
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.source.workspaces import CandidateWorkspaceStore
from aichiver.site_ai.workflow.proposals import (
    KnowledgeProposalPort,
    require_knowledge_proposal_port,
)

from .models import (
    AuthoringCleanup,
    DeleteAuthoringCleanupUnavailable,
    DeleteTicket,
    DeleteTicketVerifier,
)


class CurrentRevisionVerifier:
    """Require an active replacement through the DB-authoritative reader."""

    def __init__(self, current: CurrentReleaseReader) -> None:
        if not isinstance(current, CurrentReleaseReader):
            raise TypeError("current must be CurrentReleaseReader")
        self.current = current

    def require_available(self, package_id: int) -> None:
        self.current.current(package_id)


class StoredPackageDeleteAssets:
    """Remove only assets rendered unreachable by a fresh durable ticket."""

    def __init__(
        self,
        *,
        repository: PackageRepository,
        exports: CommitExportStore,
        frontend_storage: FrontendReleaseStorage,
        workspaces: CandidateWorkspaceStore,
        knowledge_proposals: KnowledgeProposalPort,
        authoring_cleanup: AuthoringCleanup | None = None,
        authoring_cleanup_failed: Callable[[BaseException], None] | None = None,
    ) -> None:
        layout = repository.layout
        if exports.layout is not layout or exports.repository is not repository:
            raise ValueError("repository and exports must share one backend")
        if not isinstance(frontend_storage, FrontendReleaseStorage):
            raise TypeError("frontend_storage must be FrontendReleaseStorage")
        if frontend_storage.root != (
            layout.state_root / "runtime" / "frontend" / "releases"
        ):
            raise ValueError("frontend storage and repository must share one backend")
        if workspaces.layout is not layout:
            raise ValueError("workspaces and repository must share one layout")
        knowledge_proposals = require_knowledge_proposal_port(
            knowledge_proposals,
            expected_root=layout.knowledge_proposals,
        )
        if authoring_cleanup is not None and not callable(authoring_cleanup):
            raise TypeError("authoring cleanup must be callable or None")
        if authoring_cleanup_failed is not None and not callable(
            authoring_cleanup_failed
        ):
            raise TypeError("authoring cleanup failure callback must be callable")
        self.repository = repository
        self.exports = exports
        self.frontend_storage = frontend_storage
        self.workspaces = workspaces
        self.knowledge_proposals = knowledge_proposals
        self.authoring_cleanup = authoring_cleanup
        self.authoring_cleanup_failed = authoring_cleanup_failed

    def discard_superseded_workflow(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None:
        with package_asset_lock(self.repository.layout, ticket.package_id) as lease:
            lease.validate()
            verify_ticket(ticket)
            self._settle_authoring(ticket.package_id)
            lease.validate()
            self.repository.delete_job_claim_refs(ticket.job_id)
            self.workspaces.discard_job(ticket.job_id)
            self.knowledge_proposals.discard_job(ticket.job_id)
            lease.validate()

    def discard_deleted_package(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None:
        with package_asset_lock(self.repository.layout, ticket.package_id) as lease:
            lease.validate()
            verify_ticket(ticket)
            self._settle_authoring(ticket.package_id)
            lease.validate()
            self.repository.delete_job_claim_refs(ticket.job_id)
            self.workspaces.discard_job(ticket.job_id)
            self.knowledge_proposals.discard_job(ticket.job_id)
            self.frontend_storage.discard_package(ticket.package_id)
            self.exports.discard_package(ticket.package_id)
            self.repository.layout.discard_package_resources(ticket.package_id)
            for _ref, commit in self.repository.revision_refs(ticket.package_id):
                self.repository.delete_revision(ticket.package_id, commit)
            lease.validate()

    def _settle_authoring(self, package_id: int) -> None:
        cleanup = self.authoring_cleanup
        if cleanup is None:
            return
        try:
            cleanup(package_id)
        except Exception as failure:
            callback = self.authoring_cleanup_failed
            if callback is not None:
                callback(failure)
            raise DeleteAuthoringCleanupUnavailable(
                "package authoring processes did not settle reliably"
            ) from failure


__all__ = ["CurrentRevisionVerifier", "StoredPackageDeleteAssets"]
