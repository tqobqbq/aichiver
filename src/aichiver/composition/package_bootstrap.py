"""Package publication bootstrap kept outside the execution runtime graph."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.site_ai.package.layout import PackageLayout, default_package_layout
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.source.accepted import AcceptedSourceReader
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository


@dataclass(frozen=True, slots=True)
class ExecutionPackageSources:
    """Only the package layout and current reader passed into execution."""

    layout: PackageLayout
    current_packages: CurrentPackageSnapshots


def bootstrap_execution_package_sources(
    *,
    layout: PackageLayout,
    releases: PackageReleaseStore,
) -> ExecutionPackageSources:
    """Publish Package 0, then discard the write-capable bootstrap object."""

    if releases.layout is not layout or releases.repository.layout is not layout:
        raise ValueError("package releases and layout must agree")
    releases.deploy_default()
    reader = CurrentReleaseReader(layout, AcceptedSourceReader(layout))
    return ExecutionPackageSources(layout, CurrentPackageSnapshots(reader))


def build_execution_package_sources() -> ExecutionPackageSources:
    layout = default_package_layout()
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    return bootstrap_execution_package_sources(
        layout=layout,
        releases=PackageReleaseStore(layout, repository),
    )


__all__ = [
    "ExecutionPackageSources",
    "bootstrap_execution_package_sources",
    "build_execution_package_sources",
]
