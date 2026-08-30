from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass

from sqlalchemy.orm import Session

from aichiver.site_ai.package.layout import PackageLayout, default_package_layout
from aichiver.site_ai.authoring.review.proposals import KnowledgeProposalStore
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.source.workspaces import CandidateWorkspaceStore


SessionFactory = Callable[[], Session]
SessionScope = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True, slots=True)
class PackageStorageInputs:
    """Shared repository/release storage before governance is attached."""

    session_factory: SessionFactory
    session_scope: SessionScope
    layout: PackageLayout
    repository: PackageRepository
    exports: CommitExportStore

    def __post_init__(self) -> None:
        if not callable(self.session_factory):
            raise TypeError("session_factory must be callable")
        if not callable(self.session_scope):
            raise TypeError("session_scope must be callable")
        if self.repository.layout is not self.layout:
            raise ValueError("package repository must use the shared layout")
        if (
            self.exports.layout is not self.layout
            or self.exports.repository is not self.repository
        ):
            raise ValueError("package releases must use the shared repository")


@dataclass(frozen=True, slots=True)
class PackageCompositionInputs(PackageStorageInputs):
    """Shared storage with the candidate capability required by governance."""

    workspaces: CandidateWorkspaceStore
    knowledge_proposals: KnowledgeProposalStore

    def __post_init__(self) -> None:
        PackageStorageInputs.__post_init__(self)
        if self.workspaces.layout is not self.layout:
            raise ValueError("candidate workspaces must use the shared layout")
        if not isinstance(self.knowledge_proposals, KnowledgeProposalStore):
            raise TypeError("knowledge_proposals must be KnowledgeProposalStore")
        if self.knowledge_proposals.root != self.layout.knowledge_proposals:
            raise ValueError("knowledge proposals must use the shared layout")


def compose_package_storage_inputs(
    *,
    session_factory: SessionFactory,
    layout: PackageLayout,
    repository: PackageRepository,
    exports: CommitExportStore,
) -> PackageStorageInputs:
    if not callable(session_factory):
        raise TypeError("session_factory must be callable")

    @contextmanager
    def session_scope() -> Iterator[Session]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    return PackageStorageInputs(
        session_factory=session_factory,
        session_scope=session_scope,
        layout=layout,
        repository=repository,
        exports=exports,
    )


def build_package_storage_inputs() -> PackageStorageInputs:
    from aichiver.db.session import DirectSessionLocal

    layout = default_package_layout()
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    exports = CommitExportStore(layout, repository)
    return compose_package_storage_inputs(
        session_factory=DirectSessionLocal,
        layout=layout,
        repository=repository,
        exports=exports,
    )


def build_package_inputs(
    *,
    storage: PackageStorageInputs | None = None,
) -> PackageCompositionInputs:
    storage = build_package_storage_inputs() if storage is None else storage
    if type(storage) is not PackageStorageInputs:
        raise TypeError("storage must be PackageStorageInputs")
    workspaces = CandidateWorkspaceStore(storage.layout)
    project_root = storage.layout.project_root
    if project_root is None:
        raise ValueError("governance inputs require an explicit project root")
    knowledge_proposals = KnowledgeProposalStore(
        storage.layout.knowledge_proposals,
        approved_root=project_root / "scripts" / "site_packages" / "knowledge",
    )
    return PackageCompositionInputs(
        session_factory=storage.session_factory,
        session_scope=storage.session_scope,
        layout=storage.layout,
        repository=storage.repository,
        exports=storage.exports,
        workspaces=workspaces,
        knowledge_proposals=knowledge_proposals,
    )


__all__ = [
    "PackageCompositionInputs",
    "PackageStorageInputs",
    "SessionFactory",
    "SessionScope",
    "build_package_inputs",
    "build_package_storage_inputs",
    "compose_package_storage_inputs",
]
