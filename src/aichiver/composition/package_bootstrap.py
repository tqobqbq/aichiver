"""Package publication bootstrap kept outside the execution runtime graph."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.site_ai.package.layout import PackageLayout, default_package_layout
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from sqlalchemy.orm import Session
from collections.abc import Callable


@dataclass(frozen=True, slots=True)
class ExecutionPackageSources:
    """Only the package layout and current reader passed into execution."""

    layout: PackageLayout
    current_packages: CurrentPackageSnapshots


def bootstrap_execution_package_sources(
    *,
    layout: PackageLayout,
    releases: CommitExportStore,
    session_factory: Callable[[], Session],
    application_deployment_revision: str,
) -> ExecutionPackageSources:
    """Bind DB current revisions and the application-owned Package 0 source."""

    if releases.layout is not layout or releases.repository.layout is not layout:
        raise ValueError("package releases and layout must agree")
    reader = CurrentReleaseReader(
        layout,
        releases,
        session_factory,
        application_deployment_revision=application_deployment_revision,
    )
    return ExecutionPackageSources(layout, CurrentPackageSnapshots(reader))


def build_execution_package_sources() -> ExecutionPackageSources:
    from aichiver.db.session import DirectSessionLocal
    from aichiver.settings import execution_settings

    layout = default_package_layout()
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    return bootstrap_execution_package_sources(
        layout=layout,
        releases=CommitExportStore(layout, repository),
        session_factory=DirectSessionLocal,
        application_deployment_revision=(
            execution_settings().application_deployment_revision
        ),
    )


__all__ = [
    "ExecutionPackageSources",
    "bootstrap_execution_package_sources",
    "build_execution_package_sources",
]
