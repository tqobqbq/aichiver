"""Package release facade composed from focused storage owners."""

from __future__ import annotations

from aichiver.site_ai.package.durability import (
    publish_directory_durably,
    sync_directory_durably,
    sync_directory_tree_durably,
)
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.contracts import PackageReleaseError
from aichiver.site_ai.source.repository import PackageRepository

from .files import _Durability, _ReleaseFilesMixin
from .materialization import _ReleaseMaterializationMixin
from .models import PackageRelease
from .pointers import _RuntimePointersMixin


class PackageReleaseStore(
    _ReleaseMaterializationMixin,
    _RuntimePointersMixin,
    _ReleaseFilesMixin,
):
    """Materialize exact Git trees and switch atomic runtime pointers."""

    def __init__(self, layout: PackageLayout, repository: PackageRepository) -> None:
        if repository.layout != layout:
            raise PackageReleaseError("repository and release store layouts differ")
        self.layout = layout
        self.repository = repository

    @property
    def _durability(self) -> _Durability:
        """Resolve hooks at call time so one owner controls all fsync paths."""

        return _Durability(
            publish_directory=publish_directory_durably,
            sync_directory=sync_directory_durably,
            sync_directory_tree=sync_directory_tree_durably,
        )


__all__ = [
    "PackageRelease",
    "PackageReleaseStore",
]
