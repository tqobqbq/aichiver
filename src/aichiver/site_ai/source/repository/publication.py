"""Accepted-package publication and recovery state transitions."""

from __future__ import annotations

from aichiver.site_ai.package.layout import (
    nondefault_package_id,
    normalize_job_id,
    normalize_object_id,
)
from aichiver.site_ai.package.tree import PackageTree

from .errors import PackageRefConflict, PackageRepositoryError
from .lock import repository_operation_lock
from .models import AcceptedRefState, PreparedPackageCommit


class _RepositoryPublicationMixin:
    """Prepare, prove, advance, and recover linear package publications."""

    def prepare_accepted(
        self,
        *,
        package_id: object,
        job_id: object,
        candidate: PackageTree,
        expected_digest: object,
        is_new_package: bool,
        message: str | None = None,
    ) -> PreparedPackageCommit:
        """Create an accepted commit and retain it on a job-scoped ref."""

        if not isinstance(is_new_package, bool):
            raise TypeError("is_new_package must be a boolean")
        normalized_package_id = nondefault_package_id(package_id)
        normalized_job_id = normalize_job_id(job_id)
        candidate.require_digest(expected_digest)
        self.ensure()
        with repository_operation_lock(self.layout, exclusive=False):
            return self._prepare_accepted_locked(
                package_id=normalized_package_id,
                job_id=normalized_job_id,
                candidate=candidate,
                is_new_package=is_new_package,
                message=message,
            )

    def _prepare_accepted_locked(
        self,
        *,
        package_id: int,
        job_id: str,
        candidate: PackageTree,
        is_new_package: bool,
        message: str | None,
    ) -> PreparedPackageCommit:
        accepted_ref = self.layout.accepted_ref(package_id)
        candidate_ref = self.layout.publishing_ref(package_id, job_id, "candidate")
        base_ref = self.layout.publishing_ref(package_id, job_id, "base")
        accepted_now = self._read_ref_locked(accepted_ref, require_commit=True)
        base_oid = self._read_ref_locked(base_ref, require_commit=True)
        retained_candidate = self._read_ref_locked(
            candidate_ref,
            require_commit=True,
        )
        if is_new_package:
            if base_oid is not None:
                raise PackageRefConflict(
                    "new package publication unexpectedly has an activation base"
                )
            if retained_candidate is None and accepted_now is not None:
                raise PackageRefConflict(
                    "new package accepted ref has no candidate ownership journal"
                )
            if accepted_now is not None and not self._has_rooted_linear_history_locked(
                accepted_now
            ):
                raise PackageRefConflict(
                    "new package accepted history is not rooted and linear"
                )
        else:
            if base_oid is None or accepted_now is None:
                raise PackageRefConflict(
                    "existing package publication is missing its activation base"
                )
            if not self._has_rooted_linear_history_locked(base_oid):
                raise PackageRefConflict(
                    "existing package activation base is not rooted and linear"
                )
            self._require_linear_publication_history_locked(
                base_oid=base_oid,
                accepted_oid=accepted_now,
            )
            if retained_candidate is None and accepted_now != base_oid:
                raise PackageRefConflict(
                    "accepted package ref advanced without this job's candidate journal"
                )

        if retained_candidate is not None:
            parents = self._commit_parents_locked(retained_candidate)
            if accepted_now is None:
                if not is_new_package or parents:
                    raise PackageRefConflict(
                        "publishing candidate is outside the accepted package history"
                    )
            elif retained_candidate != accepted_now and parents != (accepted_now,):
                raise PackageRefConflict(
                    "publishing candidate is outside the accepted package history"
                )

        tree_oid = self._write_tree_locked(candidate)
        if (
            retained_candidate is not None
            and self._commit_tree_oid_locked(retained_candidate) == tree_oid
        ):
            commit_oid = retained_candidate
            if accepted_now == commit_oid:
                expected_accepted = accepted_now
            else:
                parents = self._commit_parents_locked(commit_oid)
                expected_accepted = parents[0] if len(parents) == 1 else None
                if len(parents) > 1 or accepted_now != expected_accepted:
                    raise PackageRefConflict(
                        "accepted package ref is outside the retained publication"
                    )
            created_commit = accepted_now != commit_oid
        else:
            if retained_candidate is not None and retained_candidate != accepted_now:
                raise PackageRefConflict(
                    "retained publication cannot be replaced before it is accepted"
                )
            expected_accepted = accepted_now
            created_commit = not (
                expected_accepted is not None
                and self._commit_tree_oid_locked(expected_accepted) == tree_oid
            )
            if created_commit:
                commit_oid = self._commit_tree_locked(
                    tree_oid,
                    parent=expected_accepted,
                    message=(
                        message
                        if message is not None
                        else f"Accept Site-AI package {package_id} for job {job_id}"
                    ),
                )
            else:
                assert expected_accepted is not None
                commit_oid = expected_accepted
            self._retain_candidate_locked(
                candidate_ref,
                commit_oid,
                expected=retained_candidate,
            )
        parents = self._commit_parents_locked(commit_oid)
        if commit_oid == base_oid:
            runtime_predecessor_oid = commit_oid
        elif len(parents) == 1:
            runtime_predecessor_oid = parents[0]
        elif not parents:
            runtime_predecessor_oid = None
        else:
            raise PackageRepositoryError(
                "package publication commit has multiple parents"
            )
        self._sync_managed_ref_directories_locked(
            (accepted_ref, base_ref, candidate_ref)
        )
        return PreparedPackageCommit(
            package_id=package_id,
            job_id=job_id,
            digest=candidate.digest,
            tree_oid=tree_oid,
            commit_oid=commit_oid,
            expected_accepted=expected_accepted,
            runtime_predecessor_oid=runtime_predecessor_oid,
            base_oid=base_oid,
            accepted_ref=accepted_ref,
            candidate_ref=candidate_ref,
            base_ref=base_ref,
            created_commit=created_commit,
            is_new_package=is_new_package,
        )

    def advance_accepted(self, prepared: PreparedPackageCommit) -> str:
        """Atomically prove the journal and CAS its accepted ref."""

        if not isinstance(prepared, PreparedPackageCommit):
            raise TypeError("prepared must be a PreparedPackageCommit")
        with repository_operation_lock(self.layout, exclusive=False):
            self._validate_prepared_locked(prepared)
            commands = (
                self._verify_ref_command(prepared.candidate_ref, prepared.commit_oid),
                self._verify_ref_command(prepared.base_ref, prepared.base_oid),
                self._update_ref_command(
                    prepared.accepted_ref,
                    prepared.commit_oid,
                    prepared.expected_accepted,
                ),
            )
            try:
                self._run_ref_transaction_locked(
                    commands,
                    message="accepted package ref changed before compare-and-swap",
                )
            except PackageRefConflict as original:
                try:
                    self._run_ref_transaction_locked(
                        (
                            self._verify_ref_command(
                                prepared.candidate_ref,
                                prepared.commit_oid,
                            ),
                            self._verify_ref_command(
                                prepared.base_ref,
                                prepared.base_oid,
                            ),
                            self._verify_ref_command(
                                prepared.accepted_ref,
                                prepared.commit_oid,
                            ),
                        ),
                        message="accepted package publication journal changed",
                    )
                except PackageRefConflict:
                    raise original
            return prepared.commit_oid

    def _validate_prepared_locked(self, prepared: PreparedPackageCommit) -> None:
        package = nondefault_package_id(prepared.package_id)
        job = normalize_job_id(prepared.job_id)
        commit = normalize_object_id(prepared.commit_oid)
        normalize_object_id(prepared.tree_oid)
        if prepared.expected_accepted is not None:
            normalize_object_id(prepared.expected_accepted)
        if prepared.base_oid is not None:
            normalize_object_id(prepared.base_oid)
        if not isinstance(prepared.is_new_package, bool):
            raise PackageRepositoryError("prepared package kind is invalid")
        if prepared.is_new_package == (prepared.base_oid is not None):
            raise PackageRepositoryError(
                "prepared package base does not match its kind"
            )
        expected_refs = (
            self.layout.accepted_ref(package),
            self.layout.publishing_ref(package, job, "candidate"),
            self.layout.publishing_ref(package, job, "base"),
        )
        if expected_refs != (
            prepared.accepted_ref,
            prepared.candidate_ref,
            prepared.base_ref,
        ):
            raise PackageRepositoryError("prepared package refs are inconsistent")
        if self._object_type_locked(commit) != "commit":
            raise PackageRepositoryError("prepared package object is not a commit")
        if self._commit_tree_oid_locked(commit) != prepared.tree_oid:
            raise PackageRepositoryError("prepared package tree is inconsistent")
        parents = self._commit_parents_locked(commit)
        if commit != prepared.expected_accepted and parents != (
            () if prepared.expected_accepted is None else (prepared.expected_accepted,)
        ):
            raise PackageRepositoryError("prepared package history is inconsistent")
        if prepared.is_new_package:
            if not self._has_rooted_linear_history_locked(commit):
                raise PackageRepositoryError(
                    "prepared new package history is not rooted and linear"
                )
        else:
            assert prepared.base_oid is not None
            if (
                prepared.expected_accepted is None
                or not self._has_rooted_linear_history_locked(prepared.base_oid)
                or not self._is_linear_descendant_locked(
                    prepared.expected_accepted,
                    prepared.base_oid,
                )
            ):
                raise PackageRepositoryError(
                    "prepared existing package history is inconsistent"
                )

    def publishing_base(self, package_id: object, job_id: object) -> str | None:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._publishing_base_locked(package_id, job_id)

    def _publishing_base_locked(
        self,
        package_id: object,
        job_id: object,
    ) -> str | None:
        return self._read_ref_locked(
            self.layout.publishing_ref(package_id, job_id, "base"),
            require_commit=True,
        )

    def publishing_candidate(self, package_id: object, job_id: object) -> str | None:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._publishing_candidate_locked(package_id, job_id)

    def _publishing_candidate_locked(
        self,
        package_id: object,
        job_id: object,
    ) -> str | None:
        return self._read_ref_locked(
            self.layout.publishing_ref(package_id, job_id, "candidate"),
            require_commit=True,
        )

    def retain_publication_base(self, package_id: object, job_id: object) -> str:
        """Freeze the accepted commit before an existing package is authored."""

        self.ensure()
        package = nondefault_package_id(package_id)
        job = normalize_job_id(job_id)
        with repository_operation_lock(self.layout, exclusive=False):
            return self._retain_publication_base_locked(package, job)

    def _retain_publication_base_locked(self, package: int, job: str) -> str:
        base_ref = self.layout.publishing_ref(package, job, "base")
        existing = self._read_ref_locked(base_ref, require_commit=True)
        if existing is not None:
            self._sync_managed_ref_directories_locked((base_ref,))
            return existing
        candidate = self._publishing_candidate_locked(package, job)
        if candidate is not None:
            raise PackageRefConflict(
                "publishing candidate exists without its activation base"
            )
        accepted = self._accepted_commit_locked(package)
        if accepted is None:
            raise PackageRepositoryError(
                f"existing package {package} has no accepted Git commit"
            )
        self._update_ref_locked(base_ref, new=accepted, expected=None)
        return accepted

    def accepted_advanced(
        self,
        package_id: object,
        job_id: object,
    ) -> AcceptedRefState:
        try:
            with repository_operation_lock(self.layout, exclusive=False):
                return self._accepted_advanced_locked(package_id, job_id)
        except PackageRepositoryError:
            return AcceptedRefState.UNKNOWN

    def _accepted_advanced_locked(
        self,
        package_id: object,
        job_id: object,
    ) -> AcceptedRefState:
        base = self._publishing_base_locked(package_id, job_id)
        accepted = self._accepted_commit_locked(package_id)
        if base is None or accepted is None:
            return AcceptedRefState.UNKNOWN
        if not self._has_rooted_linear_history_locked(base):
            return AcceptedRefState.UNKNOWN
        if accepted == base:
            return AcceptedRefState.UNCHANGED
        candidate = self._publishing_candidate_locked(package_id, job_id)
        if candidate != accepted:
            return AcceptedRefState.UNKNOWN
        if not self._is_linear_descendant_locked(accepted, base):
            return AcceptedRefState.UNKNOWN
        return AcceptedRefState.ADVANCED

    def rewind_unadvanced_candidate(
        self,
        package_id: object,
        job_id: object,
        *,
        is_new_package: bool,
    ) -> AcceptedRefState:
        """Drop only an unadvanced candidate while preserving ownership proof."""

        if not isinstance(is_new_package, bool):
            raise TypeError("is_new_package must be a boolean")
        package = nondefault_package_id(package_id)
        job = normalize_job_id(job_id)
        with repository_operation_lock(self.layout, exclusive=False):
            return self._rewind_unadvanced_candidate_locked(
                package,
                job,
                is_new_package=is_new_package,
            )

    def _rewind_unadvanced_candidate_locked(
        self,
        package: int,
        job: str,
        *,
        is_new_package: bool,
    ) -> AcceptedRefState:
        accepted_ref = self.layout.accepted_ref(package)
        base_ref = self.layout.publishing_ref(package, job, "base")
        candidate_ref = self.layout.publishing_ref(package, job, "candidate")
        accepted = self._read_ref_locked(accepted_ref, require_commit=True)
        base = self._read_ref_locked(base_ref, require_commit=True)
        candidate = self._read_ref_locked(candidate_ref, require_commit=True)

        if is_new_package:
            if base is not None:
                return AcceptedRefState.UNKNOWN
            if candidate is None:
                if accepted is not None:
                    return AcceptedRefState.UNKNOWN
                return self._verified_rewind_state_locked(
                    base_ref=base_ref,
                    base=None,
                    accepted_ref=accepted_ref,
                    accepted=None,
                    candidate_ref=candidate_ref,
                    candidate=None,
                    state=AcceptedRefState.UNCHANGED,
                )
            if accepted is None:
                if self._commit_parents_locked(candidate):
                    return AcceptedRefState.UNKNOWN
                return self._verified_rewind_state_locked(
                    base_ref=base_ref,
                    base=None,
                    accepted_ref=accepted_ref,
                    accepted=None,
                    candidate_ref=candidate_ref,
                    candidate=candidate,
                    candidate_new=None,
                    state=AcceptedRefState.UNCHANGED,
                )
            if not self._has_rooted_linear_history_locked(accepted):
                return AcceptedRefState.UNKNOWN
            if candidate == accepted:
                return self._verified_rewind_state_locked(
                    base_ref=base_ref,
                    base=None,
                    accepted_ref=accepted_ref,
                    accepted=accepted,
                    candidate_ref=candidate_ref,
                    candidate=candidate,
                    state=AcceptedRefState.ADVANCED,
                )
            if self._commit_parents_locked(candidate) == (accepted,):
                return self._verified_rewind_state_locked(
                    base_ref=base_ref,
                    base=None,
                    accepted_ref=accepted_ref,
                    accepted=accepted,
                    candidate_ref=candidate_ref,
                    candidate=candidate,
                    candidate_new=accepted,
                    state=AcceptedRefState.ADVANCED,
                )
            return AcceptedRefState.UNKNOWN

        if base is None or accepted is None:
            return AcceptedRefState.UNKNOWN
        if not self._has_rooted_linear_history_locked(
            base
        ) or not self._is_linear_descendant_locked(accepted, base):
            return AcceptedRefState.UNKNOWN
        if accepted == base:
            if candidate is None:
                candidate_new: str | None | object = ...
            elif candidate == accepted or self._commit_parents_locked(candidate) == (
                accepted,
            ):
                candidate_new = None
            else:
                return AcceptedRefState.UNKNOWN
            return self._verified_rewind_state_locked(
                base_ref=base_ref,
                base=base,
                accepted_ref=accepted_ref,
                accepted=accepted,
                candidate_ref=candidate_ref,
                candidate=candidate,
                candidate_new=candidate_new,
                state=AcceptedRefState.UNCHANGED,
            )
        if candidate == accepted:
            candidate_new = ...
        elif candidate is not None and self._commit_parents_locked(candidate) == (
            accepted,
        ):
            candidate_new = accepted
        else:
            return AcceptedRefState.UNKNOWN
        return self._verified_rewind_state_locked(
            base_ref=base_ref,
            base=base,
            accepted_ref=accepted_ref,
            accepted=accepted,
            candidate_ref=candidate_ref,
            candidate=candidate,
            candidate_new=candidate_new,
            state=AcceptedRefState.ADVANCED,
        )

    def _verified_rewind_state_locked(
        self,
        *,
        base_ref: str,
        base: str | None,
        accepted_ref: str,
        accepted: str | None,
        candidate_ref: str,
        candidate: str | None,
        candidate_new: str | None | object = ...,
        state: AcceptedRefState,
    ) -> AcceptedRefState:
        commands = [
            self._verify_ref_command(base_ref, base),
            self._verify_ref_command(accepted_ref, accepted),
        ]
        if candidate_new is ...:
            commands.append(self._verify_ref_command(candidate_ref, candidate))
        elif candidate_new is None:
            commands.append(
                self._verify_ref_command(candidate_ref, None)
                if candidate is None
                else self._delete_ref_command(candidate_ref, candidate)
            )
        else:
            assert isinstance(candidate_new, str) and candidate is not None
            commands.append(
                self._update_ref_command(candidate_ref, candidate_new, candidate)
            )
        try:
            self._run_ref_transaction_locked(
                tuple(commands),
                message="publishing candidate changed during rewind",
            )
        except PackageRefConflict:
            return AcceptedRefState.UNKNOWN
        return state

    def _retain_candidate_locked(
        self,
        ref: str,
        commit: str,
        *,
        expected: str | None,
    ) -> None:
        observed = self._read_ref_locked(ref, require_commit=True)
        if observed == commit:
            self._update_ref_locked(ref, new=commit, expected=commit)
            return
        if observed != expected:
            raise PackageRefConflict(
                "publishing candidate changed before compare-and-swap"
            )
        self._update_ref_locked(ref, new=commit, expected=expected)

    def _require_linear_publication_history_locked(
        self,
        *,
        base_oid: str | None,
        accepted_oid: str | None,
    ) -> None:
        if base_oid is None or accepted_oid is None:
            if base_oid is not None:
                raise PackageRefConflict(
                    "publishing base exists without an accepted package ref"
                )
            return
        if not self._is_linear_descendant_locked(accepted_oid, base_oid):
            raise PackageRefConflict(
                "accepted package ref diverged from its publishing base"
            )

    def _is_linear_descendant_locked(self, descendant: str, ancestor: str) -> bool:
        current = normalize_object_id(descendant)
        target = normalize_object_id(ancestor)
        visited: set[str] = set()
        while current != target:
            if current in visited:
                return False
            visited.add(current)
            parents = self._commit_parents_locked(current)
            if len(parents) != 1:
                return False
            current = parents[0]
        return True

    def _has_rooted_linear_history_locked(self, commit_oid: str) -> bool:
        current = normalize_object_id(commit_oid)
        visited: set[str] = set()
        while True:
            if current in visited:
                return False
            visited.add(current)
            parents = self._commit_parents_locked(current)
            if not parents:
                return True
            if len(parents) != 1:
                return False
            current = parents[0]
