from __future__ import annotations

from pathlib import Path

from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.package.tree import PackageTree, PackageTreeEntry
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository


def _store(
    tmp_path: Path,
) -> tuple[PackageLayout, PackageRepository, PackageReleaseStore]:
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
    return layout, repository, PackageReleaseStore(layout, repository)


def _tree(*entries: tuple[str, bytes, int]) -> PackageTree:
    return PackageTree.from_entries(
        PackageTreeEntry(path=path, data=data, mode=mode)
        for path, data, mode in entries
    )


def _prepare(
    repository: PackageRepository,
    package_id: int,
    job_id: str,
    tree: PackageTree,
    *,
    is_new_package: bool = True,
):
    return repository.prepare_accepted(
        package_id=package_id,
        job_id=job_id,
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=is_new_package,
    )


def _prepare_existing(
    repository: PackageRepository,
    package_id: int,
    job_id: str,
    tree: PackageTree,
):
    if repository.publishing_base(package_id, job_id) is None:
        repository.retain_publication_base(package_id, job_id)
    return _prepare(
        repository,
        package_id,
        job_id,
        tree,
        is_new_package=False,
    )
