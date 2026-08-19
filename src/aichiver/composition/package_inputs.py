from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass

from sqlalchemy.orm import Session

from aichiver.site_ai.package.layout import PackageLayout, default_package_layout
from aichiver.site_ai.source.candidates import CandidateStore
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository


SessionFactory = Callable[[], Session]
SessionScope = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True, slots=True)
class PackageStorageInputs:
    """Shared repository/release storage before governance is attached."""

    session_factory: SessionFactory
    session_scope: SessionScope
    layout: PackageLayout
    repository: PackageRepository
    releases: PackageReleaseStore

    def __post_init__(self) -> None:
        if not callable(self.session_factory):
            raise TypeError("session_factory must be callable")
        if not callable(self.session_scope):
            raise TypeError("session_scope must be callable")
        if self.repository.layout is not self.layout:
            raise ValueError("package repository must use the shared layout")
        if (
            self.releases.layout is not self.layout
            or self.releases.repository is not self.repository
        ):
            raise ValueError("package releases must use the shared repository")


@dataclass(frozen=True, slots=True)
class PackageCompositionInputs(PackageStorageInputs):
    """Shared storage with the candidate capability required by governance."""

    candidates: CandidateStore

    def __post_init__(self) -> None:
        PackageStorageInputs.__post_init__(self)
        if self.candidates.root != self.layout.candidates:
            raise ValueError("candidate store must use the shared layout")


def compose_package_storage_inputs(
    *,
    session_factory: SessionFactory,
    layout: PackageLayout,
    repository: PackageRepository,
    releases: PackageReleaseStore,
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
        releases=releases,
    )


def compose_package_inputs(
    *,
    session_factory: SessionFactory,
    layout: PackageLayout,
    repository: PackageRepository,
    releases: PackageReleaseStore,
    candidates: CandidateStore,
) -> PackageCompositionInputs:
    storage = compose_package_storage_inputs(
        session_factory=session_factory,
        layout=layout,
        repository=repository,
        releases=releases,
    )
    return _attach_candidates(storage, candidates)


def _attach_candidates(
    storage: PackageStorageInputs,
    candidates: CandidateStore,
) -> PackageCompositionInputs:
    return PackageCompositionInputs(
        session_factory=storage.session_factory,
        session_scope=storage.session_scope,
        layout=storage.layout,
        repository=storage.repository,
        releases=storage.releases,
        candidates=candidates,
    )


def build_package_storage_inputs() -> PackageStorageInputs:
    from aichiver.db.session import DirectSessionLocal

    layout = default_package_layout()
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    releases = PackageReleaseStore(layout, repository)
    return compose_package_storage_inputs(
        session_factory=DirectSessionLocal,
        layout=layout,
        repository=repository,
        releases=releases,
    )


def build_package_inputs(
    *,
    storage: PackageStorageInputs | None = None,
) -> PackageCompositionInputs:
    storage = build_package_storage_inputs() if storage is None else storage
    if type(storage) is not PackageStorageInputs:
        raise TypeError("storage must be PackageStorageInputs")
    candidates = CandidateStore(storage.layout.candidates)
    candidates.ensure()
    return _attach_candidates(storage, candidates)


__all__ = [
    "PackageCompositionInputs",
    "PackageStorageInputs",
    "SessionFactory",
    "SessionScope",
    "build_package_inputs",
    "build_package_storage_inputs",
    "compose_package_inputs",
    "compose_package_storage_inputs",
]
