"""Filesystem and Git cleanup for the package-delete saga."""

from __future__ import annotations

from typing import Callable

from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.source.candidates import CandidateStore
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository

from .models import (
    AuthoringCleanup,
    DeleteAuthoringCleanupUnavailable,
    DeleteTicket,
    DeleteTicketVerifier,
)


class ReleaseSnapshotVerifier:
    """Use the immutable runtime store as replacement snapshot authority."""

    def __init__(self, releases: PackageReleaseStore) -> None:
        self.releases = releases

    def require_available(self, package_id: int) -> None:
        self.releases.current(package_id)


class StoredPackageDeleteAssets:
    """Idempotent cleanup fenced by fresh durable ticket ownership."""

    def __init__(
        self,
        *,
        repository: PackageRepository,
        releases: PackageReleaseStore,
        candidates: CandidateStore,
        authoring_cleanup: AuthoringCleanup | None = None,
        authoring_cleanup_failed: Callable[[BaseException], None] | None = None,
    ) -> None:
        if releases.repository.layout != repository.layout:
            raise ValueError("repository and release store must share one backend")
        if candidates.root != repository.layout.candidates:
            raise ValueError("candidate and package stores must share one layout")
        if authoring_cleanup is not None and not callable(authoring_cleanup):
            raise TypeError("authoring cleanup must be callable or None")
        if authoring_cleanup_failed is not None and not callable(
            authoring_cleanup_failed
        ):
            raise TypeError("authoring cleanup failure callback must be callable")
        self.repository = repository
        self.releases = releases
        self.candidates = candidates
        self.authoring_cleanup = authoring_cleanup
        self.authoring_cleanup_failed = authoring_cleanup_failed

    def discard_superseded_workflow(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None:
        with package_asset_lock(
            self.repository.layout,
            ticket.package_id,
        ) as lease:
            lease.validate()
            verify_ticket(ticket)
            lease.validate()
            self._settle_authoring(ticket.package_id)
            lease.validate()
            self.repository.ensure()
            self.repository.delete_job_refs(ticket.package_id, str(ticket.job_id))
            self.candidates.discard_job(
                ticket.job_id,
                expected_package_id=ticket.package_id,
            )
            lease.validate()

    def discard_deleted_package(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None:
        with package_asset_lock(
            self.repository.layout,
            ticket.package_id,
        ) as lease:
            lease.validate()
            verify_ticket(ticket)
            lease.validate()
            self._settle_authoring(ticket.package_id)
            lease.validate()
            self.repository.ensure()
            pointer = self.releases.pointer_commit(ticket.package_id)
            if pointer is not None:
                self.releases.clear_pointer(
                    ticket.package_id,
                    expected_commit=pointer,
                )
            accepted = self.repository.accepted_commit(ticket.package_id)
            if accepted is not None:
                self.repository.delete_accepted(
                    ticket.package_id,
                    expected=accepted,
                )
            self.repository.delete_job_refs(ticket.package_id, str(ticket.job_id))
            self.candidates.discard_job(
                ticket.job_id,
                expected_package_id=ticket.package_id,
            )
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


__all__ = ["ReleaseSnapshotVerifier", "StoredPackageDeleteAssets"]
