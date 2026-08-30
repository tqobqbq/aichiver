"""Claim-scoped candidate commits built with private Git indexes."""

from __future__ import annotations

from pathlib import Path
import stat

from aichiver.site_ai.package.layout import nondefault_package_id
from aichiver.site_ai.package.durability import sync_directory_durably
from aichiver.site_ai.package.errors import SitePackageError

from .errors import PackageRefConflict, PackageRepositoryError
from .lock import repository_operation_lock
from .models import CandidateCommit
from .oid import normalize_object_id
from .process import _single_line
from .refs import normalize_repository_job_id


class _RepositoryCommitsMixin:
    @staticmethod
    def object_id(value: object) -> str:
        """Normalize an object ID without requiring that it is still reachable."""

        return normalize_object_id(value)

    def require_commit(self, commit_oid: object) -> str:
        """Validate one business revision at the sole Git object boundary."""

        with repository_operation_lock(self.layout, exclusive=False):
            return self._require_commit_locked(commit_oid)

    def commit_candidate(
        self,
        *,
        package_id: object,
        job_id: object,
        claim_epoch: int,
        expected_current: object | None,
        base_commit: object | None,
        message: str | None = None,
    ) -> CandidateCommit:
        """Commit the exact claim workspace and CAS its epoch-private current ref."""

        self.ensure()
        package = nondefault_package_id(package_id)
        job = normalize_repository_job_id(job_id)
        current = (
            None if expected_current is None else normalize_object_id(expected_current)
        )
        base = None if base_commit is None else normalize_object_id(base_commit)
        if current is not None and base != current:
            raise PackageRefConflict(
                "an existing job current ref must be the next commit parent"
            )
        worktree = self.layout.candidate_workspace(job, claim_epoch)
        index = self.layout.candidate_index(job, claim_epoch)
        ref = self.layout.job_ref(job, claim_epoch, "current")
        if not worktree.is_dir() or worktree.is_symlink():
            raise PackageRepositoryError("candidate workspace is unavailable")
        if index.parent != worktree.parent:
            raise PackageRepositoryError("candidate index escaped its claim")
        if message is None:
            message = f"Site-AI candidate for job {job} claim {claim_epoch}"
        if not isinstance(message, str) or not message or "\x00" in message:
            raise PackageRepositoryError("candidate commit message is invalid")

        environment = {"GIT_INDEX_FILE": str(index), "GIT_WORK_TREE": str(worktree)}
        with repository_operation_lock(self.layout):
            _discard_stale_index_lock(index)
            observed = self._read_ref_locked(ref, require_commit=True)
            if observed != current:
                raise PackageRefConflict("job candidate changed before compare-and-swap")
            if base is None:
                self._git(
                    "--work-tree=" + str(worktree),
                    "read-tree",
                    "--empty",
                    cwd=worktree,
                    environment=environment,
                )
            else:
                self._require_commit_locked(base)
                self._git(
                    "--work-tree=" + str(worktree),
                    "read-tree",
                    base,
                    cwd=worktree,
                    environment=environment,
                )
            self._git(
                "--work-tree=" + str(worktree),
                "add",
                "-A",
                "-f",
                "--",
                ".",
                cwd=worktree,
                environment=environment,
            )
            tree = normalize_object_id(
                _single_line(
                    self._git(
                        "write-tree",
                        cwd=worktree,
                        environment=environment,
                    ).stdout,
                    label="Git tree",
                )
            )
            if base is not None and self._commit_tree_oid_locked(base) == tree:
                commit = base
                created = False
            else:
                arguments = ["commit-tree", tree]
                if base is not None:
                    arguments.extend(("-p", base))
                arguments.extend(("-F", "-"))
                commit = normalize_object_id(
                    _single_line(
                        self._git(
                            *arguments,
                            input_bytes=(message.rstrip("\n") + "\n").encode(),
                        ).stdout,
                        label="Git commit",
                    )
                )
                created = True
            parents_match = (
                True
                if not created
                else self._commit_parents_locked(commit)
                == (() if base is None else (base,))
            )
            if self._commit_tree_oid_locked(commit) != tree or not parents_match:
                raise PackageRepositoryError("candidate commit failed exact verification")
            try:
                self._update_ref_locked(ref, new=commit, expected=current)
            except BaseException:
                if self._read_ref_locked(ref, require_commit=True) != commit:
                    raise
                # update-ref may have completed before a durability-barrier
                # failure.  Re-establish the loose/packed-ref ancestry before
                # treating the target readback as success.
                self._sync_managed_ref_directories_locked((ref,))
            return CandidateCommit(
                package_id=package,
                job_id=job,
                claim_epoch=claim_epoch,
                commit_oid=commit,
                created_commit=created,
            )

    def candidate_commit(
        self,
        job_id: object,
        claim_epoch: int,
        *,
        kind: str = "current",
    ) -> str | None:
        return self.read_ref(
            self.layout.job_ref(
                normalize_repository_job_id(job_id),
                claim_epoch,
                kind,
            ),
            require_commit=True,
        )

    def retain_candidate(
        self,
        *,
        job_id: object,
        claim_epoch: int,
        commit_oid: object,
        expected: object | None,
    ) -> str:
        """CAS an existing commit into one claim's current reachability ref."""

        commit = normalize_object_id(commit_oid)
        previous = None if expected is None else normalize_object_id(expected)
        ref = self.layout.job_ref(
            normalize_repository_job_id(job_id),
            claim_epoch,
            "current",
        )
        with repository_operation_lock(self.layout):
            self._require_commit_locked(commit)
            observed = self._read_ref_locked(ref, require_commit=True)
            if observed == commit:
                self._sync_managed_ref_directories_locked((ref,))
                return commit
            if observed != previous:
                raise PackageRefConflict(
                    "job candidate changed before compare-and-swap"
                )
            try:
                self._update_ref_locked(ref, new=commit, expected=previous)
            except BaseException:
                if self._read_ref_locked(ref, require_commit=True) != commit:
                    raise
                self._sync_managed_ref_directories_locked((ref,))
        return commit

    def retain_best(
        self,
        *,
        job_id: object,
        claim_epoch: int,
        commit_oid: object,
        expected: object | None,
    ) -> str:
        commit = normalize_object_id(commit_oid)
        previous = None if expected is None else normalize_object_id(expected)
        ref = self.layout.job_ref(
            normalize_repository_job_id(job_id),
            claim_epoch,
            "best",
        )
        with repository_operation_lock(self.layout):
            self._require_commit_locked(commit)
            observed = self._read_ref_locked(ref, require_commit=True)
            if observed == commit:
                self._sync_managed_ref_directories_locked((ref,))
                return commit
            if observed != previous:
                raise PackageRefConflict("best candidate changed before compare-and-swap")
            try:
                self._update_ref_locked(ref, new=commit, expected=previous)
            except BaseException:
                if self._read_ref_locked(ref, require_commit=True) != commit:
                    raise
                self._sync_managed_ref_directories_locked((ref,))
        return commit

    def retain_revision(self, package_id: object, commit_oid: object) -> str:
        """Create the immutable reachability ref for one package revision."""

        package = nondefault_package_id(package_id)
        commit = normalize_object_id(commit_oid)
        ref = self.layout.revision_ref(package, commit)
        with repository_operation_lock(self.layout):
            self._require_commit_locked(commit)
            observed = self._read_ref_locked(ref, require_commit=True)
            if observed is None:
                try:
                    self._update_ref_locked(ref, new=commit, expected=None)
                except BaseException:
                    if self._read_ref_locked(ref, require_commit=True) != commit:
                        raise
                    self._sync_managed_ref_directories_locked((ref,))
            elif observed != commit:
                raise PackageRefConflict("immutable package revision ref changed")
            else:
                self._sync_managed_ref_directories_locked((ref,))
        return ref

    def _require_commit_locked(self, commit_oid: object) -> str:
        commit = normalize_object_id(commit_oid)
        if self._object_type_locked(commit) != "commit":
            raise PackageRepositoryError("Git object is not a commit")
        return commit


def _discard_stale_index_lock(index: Path) -> None:
    lock = Path(str(index) + ".lock")
    try:
        metadata = lock.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PackageRepositoryError("candidate index lock is unavailable") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise PackageRepositoryError("candidate index lock is not a plain file")
    try:
        lock.unlink()
        sync_directory_durably(lock.parent)
    except (OSError, SitePackageError) as exc:
        raise PackageRepositoryError("candidate index lock could not be removed") from exc


__all__ = []
