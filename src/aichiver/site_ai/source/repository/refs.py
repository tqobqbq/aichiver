"""Managed Git refs, compare-and-swap transactions, and durability barriers."""

from __future__ import annotations

from pathlib import Path
import stat

from aichiver.site_ai.package.durability import sync_directory_durably
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.package.layout import (
    PackageLayoutError,
    nondefault_package_id,
    normalize_job_id,
    normalize_object_id,
)
from aichiver.site_ai.source.accepted import (
    AcceptedSourceError,
    read_accepted_commit,
)

from .errors import PackageRefConflict, PackageRepositoryError
from .lock import repository_operation_lock
from .models import PublishingRefs
from .process import _error_text, _single_line


class _RepositoryRefsMixin:
    """Read and atomically mutate the repository's managed ref namespace."""

    def _cleanup_stale_managed_ref_locks_locked(self) -> None:
        """Remove only proved crash leftovers while holding repository EX."""

        candidates: list[tuple[Path, str | None]] = []
        directories = {self.path}
        packed_lock = self.path / "packed-refs.lock"
        if packed_lock.exists() or packed_lock.is_symlink():
            candidates.append((packed_lock, None))

        managed_root = self.path / "refs" / "packages"
        if managed_root.exists() or managed_root.is_symlink():
            try:
                root_metadata = managed_root.lstat()
            except OSError as exc:
                raise PackageRepositoryError(
                    "managed Git ref directory cannot be inspected"
                ) from exc
            if stat.S_ISLNK(root_metadata.st_mode) or not stat.S_ISDIR(
                root_metadata.st_mode
            ):
                raise PackageRepositoryError(
                    "managed Git ref directory is not a plain directory"
                )
            directories.add(managed_root)
            try:
                entries = tuple(managed_root.rglob("*"))
            except OSError as exc:
                raise PackageRepositoryError(
                    "managed Git ref directory cannot be scanned"
                ) from exc
            for entry in entries:
                try:
                    metadata = entry.lstat()
                except OSError as exc:
                    raise PackageRepositoryError(
                        "managed Git ref entry cannot be inspected"
                    ) from exc
                if stat.S_ISLNK(metadata.st_mode):
                    raise PackageRepositoryError(
                        "managed Git ref entry must not be a symlink"
                    )
                if stat.S_ISDIR(metadata.st_mode):
                    directories.add(entry)
                    continue
                if not stat.S_ISREG(metadata.st_mode):
                    raise PackageRepositoryError(
                        "managed Git ref entry is not a plain file"
                    )
                if not entry.name.endswith(".lock"):
                    continue
                relative = entry.relative_to(self.path).as_posix()
                ref = relative.removesuffix(".lock")
                try:
                    require_managed_ref(ref)
                except PackageRepositoryError as exc:
                    raise PackageRepositoryError(
                        f"invalid managed Git ref lock: {relative}"
                    ) from exc
                candidates.append((entry, ref))

        for path, _ref in candidates:
            try:
                metadata = path.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise PackageRepositoryError(
                    f"stale Git ref lock cannot be inspected: {path.name}"
                ) from exc
            if (
                stat.S_ISLNK(metadata.st_mode)
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
            ):
                raise PackageRepositoryError(
                    f"stale Git ref lock is not a private file: {path.name}"
                )
            try:
                path.unlink()
            except OSError as exc:
                raise PackageRepositoryError(
                    f"stale Git ref lock cannot be removed: {path.name}"
                ) from exc
        # Repeat this barrier after a previous unlink whose fsync result was lost.
        self._sync_repository_directories_locked(directories)

    def _sync_managed_ref_directories_locked(self, refs: tuple[str, ...]) -> None:
        """Persist loose-ref ancestry and packed-ref renames after Git exits."""

        self._require_repository()
        directories = {self.path}
        for ref in refs:
            normalized = require_managed_ref(ref)
            current = self.path
            for part in normalized.split("/")[:-1]:
                candidate = current / part
                try:
                    metadata = candidate.lstat()
                except FileNotFoundError:
                    break
                except OSError as exc:
                    raise PackageRepositoryError(
                        f"Git ref directory cannot be inspected: {candidate}"
                    ) from exc
                if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                    raise PackageRepositoryError(
                        f"Git ref parent is not a plain directory: {candidate}"
                    )
                directories.add(candidate)
                current = candidate
        self._sync_repository_directories_locked(directories)

    def _sync_repository_directories_locked(self, directories: set[Path]) -> None:
        for directory in sorted(
            directories,
            key=lambda path: len(path.relative_to(self.path).parts),
            reverse=True,
        ):
            try:
                sync_directory_durably(directory)
            except SitePackageError as exc:
                raise PackageRepositoryError(
                    f"Git ref directory could not be synchronized: {directory}"
                ) from exc

    def accepted_ref(self, package_id: object) -> str:
        return self.layout.accepted_ref(package_id)

    def accepted_commit(self, package_id: object) -> str | None:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._accepted_commit_locked(package_id)

    def _accepted_commit_locked(self, package_id: object) -> str | None:
        try:
            return read_accepted_commit(
                self.layout,
                package_id,
                timeout_seconds=self.git_timeout_seconds,
            )
        except AcceptedSourceError as exc:
            raise PackageRepositoryError(str(exc)) from exc

    def read_ref(self, ref: str, *, require_commit: bool = False) -> str | None:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._read_ref_locked(ref, require_commit=require_commit)

    def _read_ref_locked(
        self,
        ref: str,
        *,
        require_commit: bool = False,
    ) -> str | None:
        self._require_repository()
        require_managed_ref(ref)
        result = self._git(
            "for-each-ref",
            "--format=%(refname)%00%(objectname)%00%(symref)%00%(objecttype)",
            "--count=2",
            ref,
        )
        records = result.stdout.splitlines()
        if not records:
            symbolic = self._git(
                "symbolic-ref",
                "--quiet",
                "--no-recurse",
                ref,
                check=False,
            )
            if symbolic.returncode == 0:
                raise PackageRepositoryError(
                    f"managed package ref must not be symbolic: {ref}"
                )
            if symbolic.returncode != 1:
                raise PackageRepositoryError(_error_text(symbolic))
            return None
        if len(records) != 1:
            raise PackageRepositoryError(f"Git ref lookup is ambiguous: {ref}")
        try:
            observed_ref, oid, symbolic_ref, object_type = (
                value.decode("ascii") for value in records[0].split(b"\0")
            )
        except (UnicodeDecodeError, ValueError) as exc:
            raise PackageRepositoryError(f"Git ref output is invalid: {ref}") from exc
        if observed_ref != ref:
            raise PackageRepositoryError(f"Git ref lookup escaped its target: {ref}")
        if symbolic_ref:
            raise PackageRepositoryError(
                f"managed package ref must not be symbolic: {ref}"
            )
        normalize_object_id(oid)
        if require_commit and object_type != "commit":
            raise PackageRepositoryError(
                f"package ref does not point to a commit: {ref}"
            )
        return oid

    def object_type(self, oid: object) -> str:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._object_type_locked(oid)

    def _object_type_locked(self, oid: object) -> str:
        normalized = normalize_object_id(oid)
        result = self._git("cat-file", "-t", normalized, check=False)
        if result.returncode != 0:
            raise PackageRepositoryError(
                f"Git object is missing or corrupt: {normalized}: {_error_text(result)}"
            )
        return _single_line(result.stdout, label=f"Git object {normalized}")

    def commit_tree_oid(self, commit_oid: object) -> str:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._commit_tree_oid_locked(commit_oid)

    def _commit_tree_oid_locked(self, commit_oid: object) -> str:
        commit = normalize_object_id(commit_oid)
        if self._object_type_locked(commit) != "commit":
            raise PackageRepositoryError(f"Git object is not a commit: {commit}")
        result = self._git("show", "-s", "--format=%T", commit)
        tree = _single_line(result.stdout, label=f"commit tree {commit}")
        normalize_object_id(tree)
        return tree

    def commit_parents(self, commit_oid: object) -> tuple[str, ...]:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._commit_parents_locked(commit_oid)

    def _commit_parents_locked(self, commit_oid: object) -> tuple[str, ...]:
        commit = normalize_object_id(commit_oid)
        result = self._git("rev-list", "--parents", "-n", "1", commit)
        values = _single_line(result.stdout, label=f"commit parents {commit}").split()
        if not values or values[0] != commit:
            raise PackageRepositoryError(f"could not read commit parents: {commit}")
        for parent in values[1:]:
            normalize_object_id(parent)
        return tuple(values[1:])

    def delete_ref(self, ref: str, *, expected: object) -> bool:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._delete_ref_locked(ref, expected=expected)

    def _delete_ref_locked(self, ref: str, *, expected: object) -> bool:
        normalized = normalize_object_id(expected)
        current = self._read_ref_locked(ref)
        if current is None:
            self._sync_managed_ref_directories_locked((ref,))
            return False
        if current != normalized:
            raise PackageRefConflict(f"Git ref changed before deletion: {ref}")
        self._delete_refs_locked(((ref, normalized),))
        return True

    def delete_job_refs(self, package_id: object, job_id: object) -> tuple[str, ...]:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._delete_job_refs_locked(package_id, job_id)

    def _delete_job_refs_locked(
        self,
        package_id: object,
        job_id: object,
    ) -> tuple[str, ...]:
        package = nondefault_package_id(package_id)
        job = normalize_job_id(job_id)
        refs = (
            self.layout.publishing_ref(package, job, "base"),
            self.layout.publishing_ref(package, job, "candidate"),
        )
        present = tuple(
            (ref, oid)
            for ref in refs
            if (oid := self._read_ref_locked(ref)) is not None
        )
        if present:
            self._delete_refs_locked(present)
        else:
            self._sync_managed_ref_directories_locked(refs)
        return tuple(ref for ref, _oid in present)

    def publishing_refs(self) -> tuple[PublishingRefs, ...]:
        """Return every job-scoped publication journal in canonical order."""

        with repository_operation_lock(self.layout, exclusive=False):
            return self._publishing_refs_locked()

    def _publishing_refs_locked(self) -> tuple[PublishingRefs, ...]:
        self._require_repository()
        result = self._git(
            "for-each-ref",
            "--format=%(refname) %(objectname)",
            "refs/packages",
        )
        grouped: dict[tuple[int, str], dict[str, str]] = {}
        try:
            lines = result.stdout.decode("ascii").splitlines()
        except UnicodeDecodeError as exc:
            raise PackageRepositoryError("managed Git refs are not ASCII") from exc
        for line in lines:
            values = line.split(" ")
            if len(values) != 2:
                raise PackageRepositoryError("managed Git ref output is malformed")
            ref, oid = values
            normalize_object_id(oid)
            parts = ref.split("/")
            if len(parts) == 4 and parts[:2] == ["refs", "packages"]:
                if parts[3] != "accepted":
                    raise PackageRepositoryError("unknown managed Git ref")
                nondefault_package_id(parts[2])
                continue
            require_managed_ref(ref)
            package = nondefault_package_id(parts[2])
            job = normalize_job_id(parts[4])
            kind = parts[5]
            entry = grouped.setdefault((package, job), {})
            if kind in entry:
                raise PackageRepositoryError("duplicate managed Git ref")
            entry[kind] = oid
        return tuple(
            PublishingRefs(
                package_id=package,
                job_id=job,
                base_oid=refs.get("base"),
                candidate_oid=refs.get("candidate"),
            )
            for (package, job), refs in sorted(grouped.items())
        )

    def accepted_refs(self) -> tuple[tuple[int, str], ...]:
        """Return every public accepted ref in package-id order."""

        with repository_operation_lock(self.layout, exclusive=False):
            return self._accepted_refs_locked()

    def _accepted_refs_locked(self) -> tuple[tuple[int, str], ...]:
        self._require_repository()
        result = self._git(
            "for-each-ref",
            "--format=%(refname) %(objectname)",
            "refs/packages",
        )
        accepted: list[tuple[int, str]] = []
        try:
            lines = result.stdout.decode("ascii").splitlines()
        except UnicodeDecodeError as exc:
            raise PackageRepositoryError("managed Git refs are not ASCII") from exc
        for line in lines:
            values = line.split(" ")
            if len(values) != 2:
                raise PackageRepositoryError("managed Git ref output is malformed")
            ref, oid = values
            parts = ref.split("/")
            if len(parts) == 4 and parts[:2] == ["refs", "packages"]:
                if parts[3] != "accepted":
                    raise PackageRepositoryError("unknown managed Git ref")
                package = nondefault_package_id(parts[2])
                normalize_object_id(oid)
                accepted.append((package, oid))
        return tuple(sorted(accepted))

    def delete_publishing_candidate(
        self,
        package_id: object,
        job_id: object,
    ) -> bool:
        with repository_operation_lock(self.layout, exclusive=False):
            ref = self.layout.publishing_ref(package_id, job_id, "candidate")
            current = self._read_ref_locked(ref)
            if current is None:
                self._sync_managed_ref_directories_locked((ref,))
                return False
            return self._delete_ref_locked(ref, expected=current)

    def delete_accepted(self, package_id: object, *, expected: object) -> bool:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._delete_ref_locked(
                self.accepted_ref(package_id),
                expected=expected,
            )

    def _update_ref_locked(
        self,
        ref: str,
        *,
        new: str,
        expected: str | None,
    ) -> None:
        self._run_ref_transaction_locked(
            (self._update_ref_command(ref, new, expected),),
            message=f"Git ref compare-and-swap failed for {ref}",
        )

    def _delete_refs_locked(self, refs: tuple[tuple[str, str], ...]) -> None:
        normalized = tuple(
            (require_managed_ref(ref), normalize_object_id(oid)) for ref, oid in refs
        )
        self._run_ref_transaction_locked(
            tuple(self._delete_ref_command(ref, oid) for ref, oid in normalized),
            message="Git ref deletion compare-and-swap failed",
        )

    def _run_ref_transaction_locked(
        self,
        commands: tuple[str, ...],
        *,
        message: str,
    ) -> None:
        refs = _ref_transaction_refs(commands)
        payload = "\n".join(
            ("start", "option no-deref", *commands, "prepare", "commit", "")
        ).encode("ascii")
        try:
            result = self._git(
                "update-ref",
                "--stdin",
                input_bytes=payload,
                check=False,
            )
        except BaseException:
            self._managed_ref_locks_clean = False
            raise
        if result.returncode != 0:
            self._managed_ref_locks_clean = False
            raise PackageRefConflict(f"{message}: {_error_text(result)}")
        self._sync_managed_ref_directories_locked(refs)

    def _verify_ref_command(self, ref: str, expected: str | None) -> str:
        require_managed_ref(ref)
        return f"verify {ref} {self._ref_value_locked(expected)}"

    def _update_ref_command(
        self,
        ref: str,
        new: str,
        expected: str | None,
    ) -> str:
        require_managed_ref(ref)
        return (
            f"update {ref} {normalize_object_id(new)} "
            f"{self._ref_value_locked(expected)}"
        )

    def _delete_ref_command(self, ref: str, expected: str) -> str:
        require_managed_ref(ref)
        return f"delete {ref} {normalize_object_id(expected)}"

    def _ref_value_locked(self, oid: str | None) -> str:
        return (
            "0" * self._object_id_length_locked()
            if oid is None
            else normalize_object_id(oid)
        )

    @property
    def object_id_length(self) -> int:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._object_id_length_locked()

    def _object_id_length_locked(self) -> int:
        self._require_repository()
        if self._object_id_length is None:
            self._object_id_length = self._detect_object_id_length()
        return self._object_id_length

    def _detect_object_id_length(self) -> int:
        object_format = _single_line(
            self._git("rev-parse", "--show-object-format").stdout,
            label="Git object format",
        )
        if object_format == "sha1":
            return 40
        if object_format == "sha256":
            return 64
        raise PackageRepositoryError(f"unsupported Git object format: {object_format}")


def require_managed_ref(ref: object) -> str:
    if not isinstance(ref, str):
        raise PackageRepositoryError("package ref is invalid")
    parts = ref.split("/")
    try:
        if len(parts) == 4 and parts[:2] == ["refs", "packages"]:
            nondefault_package_id(parts[2])
            if parts[3] == "accepted":
                return ref
        elif (
            len(parts) == 6
            and parts[:2] == ["refs", "packages"]
            and parts[3] == "publishing"
            and parts[5] in {"base", "candidate"}
        ):
            nondefault_package_id(parts[2])
            normalize_job_id(parts[4])
            return ref
    except PackageLayoutError as exc:
        raise PackageRepositoryError("package ref is invalid") from exc
    raise PackageRepositoryError("package ref is outside the managed namespace")


def _ref_transaction_refs(commands: tuple[str, ...]) -> tuple[str, ...]:
    if not commands:
        raise PackageRepositoryError("Git ref transaction has no commands")
    refs: set[str] = set()
    for command in commands:
        fields = command.split(" ")
        expected_fields = {"verify": 3, "delete": 3, "update": 4}
        if (
            not fields
            or fields[0] not in expected_fields
            or len(fields) != expected_fields[fields[0]]
            or any(not field for field in fields)
        ):
            raise PackageRepositoryError("Git ref transaction command is invalid")
        refs.add(require_managed_ref(fields[1]))
    return tuple(sorted(refs))
