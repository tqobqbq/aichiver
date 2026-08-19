"""Immutable Git-tree materialization and verification."""

from __future__ import annotations

from uuid import uuid4

from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.package.layout import PackageLayout, nondefault_package_id
from aichiver.site_ai.package.tree import PackageTree
from aichiver.site_ai.source.contracts import (
    PackageReleaseError,
    RuntimePointerConflict,
    RuntimeSnapshot,
)
from aichiver.site_ai.source.repository import (
    PackageRepository,
    PreparedPackageCommit,
)
from aichiver.site_ai.source.release_integrity import verify_release_files

from .files import (
    _COMPLETE_MARKER,
    _DEFAULT_DEPLOYMENT_PROFILE,
    _DEFAULT_POINTER_PROFILE,
    _RELEASE_MANIFEST,
    _RELEASE_PROFILE,
    _Durability,
    _canonical_json,
    _complete_bytes,
    _ensure_plain_directory,
    _make_tree_read_only,
    _object_id,
    _remove_private_tree,
    _replace_file_durably,
    _sha256,
    _write_new_file,
    _write_package_tree,
)
from .models import PackageRelease


class _ReleaseMaterializationMixin:
    layout: PackageLayout
    repository: PackageRepository
    _durability: _Durability

    def deploy_default(self) -> RuntimeSnapshot:
        """Materialize and atomically select the current Package 0 deployment."""

        self.layout.ensure_directories()
        tree = PackageTree.capture(self.layout.default_package_root)
        with self._default_deployment_lock():
            final = self.layout.default_deployment(tree.digest)
            if final.exists() or final.is_symlink():
                durability = self._durability
                durability.sync_directory_tree(final)
                durability.sync_directory(final.parent)
                durability.sync_directory(final.parent.parent)
                snapshot = self._verify_default_deployment(tree.digest)
            else:
                staging = self.layout.default_deployment_staging / uuid4().hex
                staging.mkdir(mode=0o700)
                try:
                    source = staging / "source"
                    source.mkdir(mode=0o700)
                    _write_package_tree(source, tree)
                    manifest = {
                        "profile": _DEFAULT_DEPLOYMENT_PROFILE,
                        "package_id": 0,
                        "source_digest": tree.digest,
                    }
                    manifest_bytes = _canonical_json(manifest)
                    _write_new_file(
                        staging / _RELEASE_MANIFEST,
                        manifest_bytes,
                        mode=0o444,
                    )
                    _make_tree_read_only(source)
                    self._durability.sync_directory_tree(staging)
                    _write_new_file(
                        staging / _COMPLETE_MARKER,
                        _complete_bytes(manifest_bytes),
                        mode=0o444,
                    )
                    staging.chmod(0o555)
                    durability = self._durability
                    durability.sync_directory_tree(staging)
                    durability.publish_directory(staging, final)
                    snapshot = self._verify_default_deployment(tree.digest)
                except BaseException:
                    if staging.exists() and not staging.is_symlink():
                        _remove_private_tree(staging)
                    raise

            pointer = {
                "profile": _DEFAULT_POINTER_PROFILE,
                "package_id": 0,
                "source_digest": snapshot.digest,
                "deployment": final.relative_to(self.layout.runtime).as_posix(),
            }
            _replace_file_durably(
                self.layout.default_deployment_pointer,
                _canonical_json(pointer),
                self._durability,
            )
            current = self._current_default()
            if current.digest != tree.digest:
                raise RuntimePointerConflict(
                    "Package 0 deployment pointer changed during publication"
                )
            return current

    def materialize_prepared(self, prepared: PreparedPackageCommit) -> PackageRelease:
        return self.materialize(
            package_id=prepared.package_id,
            commit_oid=prepared.commit_oid,
            expected_digest=prepared.digest,
        )

    def materialize(
        self,
        *,
        package_id: object,
        commit_oid: object,
        expected_digest: object,
    ) -> PackageRelease:
        package = nondefault_package_id(package_id)
        commit = _object_id(commit_oid, label="release commit")
        digest = _sha256(expected_digest, label="expected release digest")
        self.repository.ensure()
        self.layout.ensure_directories()

        # One per-package lock covers Git reads, publication, pointer changes,
        # deletion, and staging cleanup.
        with self._pointer_lock(package):
            tree_oid = self.repository.commit_tree_oid(commit)
            tree = self.repository.tree_for_commit(commit)
            if tree.digest != digest:
                raise PackageReleaseError(
                    "Git tree differs from the expected release digest"
                )
            return self._materialize_locked(
                package=package,
                commit=commit,
                digest=digest,
                tree_oid=tree_oid,
                tree=tree,
            )

    def _materialize_locked(
        self,
        *,
        package: int,
        commit: str,
        digest: str,
        tree_oid: str,
        tree: PackageTree,
    ) -> PackageRelease:
        final = self.layout.release(package, commit)
        if final.exists() or final.is_symlink():
            return self._recover_existing_release(
                package_id=package,
                commit_oid=commit,
                expected_digest=digest,
            )

        _ensure_plain_directory(self.layout.package_releases(package))
        staging = self.layout.staged_release(package, uuid4().hex)
        staging.mkdir(mode=0o700)
        try:
            source = staging / "source"
            source.mkdir(mode=0o700)
            _write_package_tree(source, tree)
            manifest = {
                "profile": _RELEASE_PROFILE,
                "package_id": package,
                "commit_oid": commit,
                "tree_oid": tree_oid,
                "candidate_digest": tree.digest,
            }
            manifest_bytes = _canonical_json(manifest)
            _write_new_file(
                staging / _RELEASE_MANIFEST,
                manifest_bytes,
                mode=0o444,
            )

            # The final marker is written only after source and manifest bytes
            # are durable, so incomplete directories can never be activated.
            _make_tree_read_only(source)
            self._durability.sync_directory_tree(staging)
            _write_new_file(
                staging / _COMPLETE_MARKER,
                _complete_bytes(manifest_bytes),
                mode=0o444,
            )
            staging.chmod(0o555)
            self._durability.sync_directory_tree(staging)
            try:
                self._durability.publish_directory(staging, final)
            except SitePackageError:
                # A competing materializer may have won the no-replace rename.
                # A post-rename fsync failure remains an error for recovery.
                if staging.exists() and final.is_dir() and not final.is_symlink():
                    existing = self._recover_existing_release(
                        package_id=package,
                        commit_oid=commit,
                        expected_digest=digest,
                    )
                    _remove_private_tree(staging)
                    return existing
                raise
            return self.verify_release(
                package_id=package,
                commit_oid=commit,
                expected_digest=digest,
            )
        except BaseException:
            if staging.exists() and not staging.is_symlink():
                _remove_private_tree(staging)
            raise

    def verify_release(
        self,
        *,
        package_id: object,
        commit_oid: object,
        expected_digest: object | None = None,
    ) -> PackageRelease:
        verified = verify_release_files(
            self.layout,
            package_id=package_id,
            commit_oid=commit_oid,
            expected_digest=expected_digest,
        )
        snapshot = verified.snapshot
        assert snapshot.commit_oid is not None
        assert snapshot.tree_oid is not None
        if self.repository.commit_tree_oid(snapshot.commit_oid) != snapshot.tree_oid:
            raise PackageReleaseError("runtime release commit tree is invalid")
        git_tree = self.repository.tree_for_commit(snapshot.commit_oid)
        if (
            git_tree.entries != verified.tree.entries
            or git_tree.digest != snapshot.digest
        ):
            raise PackageReleaseError("runtime release source differs from Git")
        return PackageRelease(
            package_id=snapshot.package_id,
            root=self.layout.release(snapshot.package_id, snapshot.commit_oid),
            source=snapshot.source,
            commit_oid=snapshot.commit_oid,
            tree_oid=snapshot.tree_oid,
            digest=snapshot.digest,
        )

    def _recover_existing_release(
        self,
        *,
        package_id: int,
        commit_oid: str,
        expected_digest: str,
    ) -> PackageRelease:
        root = self.layout.release(package_id, commit_oid)
        durability = self._durability
        durability.sync_directory_tree(root)
        durability.sync_directory(root.parent)
        durability.sync_directory(root.parent.parent)
        return self.verify_release(
            package_id=package_id,
            commit_oid=commit_oid,
            expected_digest=expected_digest,
        )
