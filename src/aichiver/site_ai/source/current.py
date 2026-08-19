"""Read-only current package release resolution for execution."""

from __future__ import annotations

from typing import Protocol

from aichiver.site_ai.package.layout import PackageLayout, package_id
from aichiver.site_ai.source.contracts import (
    AcceptedSource,
    PackageReleaseError,
    RuntimePointerConflict,
    RuntimeSnapshot,
)
from aichiver.site_ai.source.release_integrity import (
    git_tree_oid,
    read_default_pointer,
    read_runtime_pointer,
    verify_default_deployment,
    verify_release_files,
)


class AcceptedSourceResolver(Protocol):
    def accepted(self, package_id: object) -> AcceptedSource | None: ...


class CurrentReleaseReader:
    """Resolve a stable current frame without exposing publication methods."""

    __slots__ = ("__accepted", "__layout")

    def __init__(
        self,
        layout: PackageLayout,
        accepted: AcceptedSourceResolver,
    ) -> None:
        if not isinstance(layout, PackageLayout):
            raise TypeError("layout must be PackageLayout")
        if not callable(getattr(accepted, "accepted", None)):
            raise TypeError("accepted must define accepted(package_id)")
        self.__layout = layout
        self.__accepted = accepted

    def current(self, package_id_value: object) -> RuntimeSnapshot:
        package = package_id(package_id_value)
        if package == 0:
            return self.__current_default()

        first_bytes, pointer = read_runtime_pointer(self.__layout, package)
        commit = str(pointer["commit_oid"])
        accepted = self.__accepted.accepted(package)
        if accepted is None or accepted.commit_oid != commit:
            raise PackageReleaseError("runtime pointer differs from accepted Git ref")
        verified = verify_release_files(
            self.__layout,
            package_id=package,
            commit_oid=commit,
            expected_digest=pointer["candidate_digest"],
        )
        snapshot = verified.snapshot
        if (
            snapshot.tree_oid != accepted.tree_oid
            or git_tree_oid(
                verified.tree,
                object_id_length=len(accepted.tree_oid),
            )
            != accepted.tree_oid
        ):
            raise PackageReleaseError("runtime release source differs from accepted Git")
        if not _pointer_matches_snapshot(pointer, snapshot):
            raise PackageReleaseError("runtime pointer metadata is inconsistent")
        try:
            second_bytes, _second = read_runtime_pointer(self.__layout, package)
        except FileNotFoundError:
            raise RuntimePointerConflict(
                "runtime pointer disappeared while opening a frame"
            ) from None
        if second_bytes != first_bytes or self.__accepted.accepted(package) != accepted:
            raise RuntimePointerConflict("runtime pointer changed while opening a frame")
        return snapshot

    def __current_default(self) -> RuntimeSnapshot:
        first_bytes, pointer = read_default_pointer(self.__layout)
        snapshot = verify_default_deployment(
            self.__layout,
            pointer["source_digest"],
        )
        try:
            second_bytes, _second = read_default_pointer(self.__layout)
        except FileNotFoundError:
            raise RuntimePointerConflict(
                "Package 0 deployment pointer disappeared while opening a frame"
            ) from None
        if second_bytes != first_bytes:
            raise RuntimePointerConflict(
                "Package 0 deployment pointer changed while opening a frame"
            )
        return snapshot


def _pointer_matches_snapshot(
    pointer: dict[str, object],
    snapshot: RuntimeSnapshot,
) -> bool:
    return (
        pointer.get("package_id") == snapshot.package_id
        and pointer.get("commit_oid") == snapshot.commit_oid
        and pointer.get("tree_oid") == snapshot.tree_oid
        and pointer.get("candidate_digest") == snapshot.digest
    )


__all__ = ["AcceptedSourceResolver", "CurrentReleaseReader"]
