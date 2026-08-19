"""Bounded Git tree reads and deterministic tree/object writes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypeAlias

from aichiver.site_ai.package.layout import PackageLayoutError, normalize_object_id
from aichiver.site_ai.package.tree import (
    PackageTree,
    PackageTreeCaptureLimits,
    PackageTreeEntry,
    PackageTreeLimitExceeded,
    SITE_AI_CANDIDATE_TREE_LIMITS,
    normalize_tree_path,
)

from .errors import PackageRepositoryError
from .lock import repository_operation_lock
from .process import _single_line

_TreeNode: TypeAlias = dict[str, "_TreeNode | PackageTreeEntry"]


@dataclass(frozen=True, slots=True)
class _GitTreeEntryMetadata:
    path: str
    mode: int
    oid: str
    size: int


@dataclass(slots=True)
class _GitTreeBudget:
    limits: PackageTreeCaptureLimits
    entries: int = 0
    files: int = 0
    total_bytes: int = 0
    total_path_bytes: int = 0
    directories: set[str] = field(default_factory=set)
    file_paths: set[str] = field(default_factory=set)

    def charge_file(self, path: str, size: int) -> None:
        normalized = normalize_tree_path(path)
        parts = normalized.split("/")
        for depth in range(1, len(parts)):
            directory = "/".join(parts[:depth])
            if directory in self.file_paths:
                raise PackageRepositoryError("Git package tree is malformed")
            if directory not in self.directories:
                self._charge_entry(directory, depth=depth)
                self.directories.add(directory)
        if normalized in self.directories or normalized in self.file_paths:
            raise PackageRepositoryError("Git package tree is malformed")
        self._charge_entry(normalized, depth=len(parts))
        if (
            self.files >= self.limits.max_files
            or size > self.limits.max_file_bytes
            or size > self.limits.max_total_bytes - self.total_bytes
        ):
            raise PackageTreeLimitExceeded()
        self.files += 1
        self.total_bytes += size
        self.file_paths.add(normalized)

    def _charge_entry(self, path: str, *, depth: int) -> None:
        path_bytes = len(path.encode("utf-8"))
        if (
            depth > self.limits.max_depth
            or self.entries >= self.limits.max_entries
            or path_bytes > self.limits.max_total_path_bytes - self.total_path_bytes
        ):
            raise PackageTreeLimitExceeded()
        self.entries += 1
        self.total_path_bytes += path_bytes


def _git_tree_listing_limit(
    limits: PackageTreeCaptureLimits,
    *,
    object_id_length: int,
) -> int:
    maximum_records = min(
        limits.max_files,
        limits.max_entries,
        limits.max_total_path_bytes,
    )
    if limits.max_depth == 0 or maximum_records == 0:
        return 0
    size_width = max(7, len(str(limits.max_file_bytes)))
    record_overhead = object_id_length + size_width + 15
    return limits.max_total_path_bytes + maximum_records * record_overhead


def _git_tree_metadata(
    payload: bytes,
    *,
    limits: PackageTreeCaptureLimits,
    object_id_length: int,
) -> tuple[_GitTreeEntryMetadata, ...]:
    if payload and not payload.endswith(b"\0"):
        raise PackageRepositoryError("Git package tree is malformed")
    budget = _GitTreeBudget(limits)
    entries: list[_GitTreeEntryMetadata] = []
    records = payload[:-1].split(b"\0") if payload else ()
    maximum_size_digits = max(1, len(str(limits.max_file_bytes)))
    for record in records:
        if not record:
            raise PackageRepositoryError("Git package tree is malformed")
        try:
            raw_metadata, raw_path = record.split(b"\t", 1)
            fields = raw_metadata.split()
            if len(fields) != 4:
                raise ValueError("unexpected ls-tree field count")
            raw_mode, raw_kind, raw_oid, raw_size = fields
            if raw_mode == b"100644":
                mode = 0o100644
            elif raw_mode == b"100755":
                mode = 0o100755
            else:
                raise ValueError("unsupported Git mode")
            if raw_kind != b"blob":
                raise ValueError("unsupported Git object kind")
            if len(raw_oid) != object_id_length:
                raise ValueError("wrong Git object id width")
            oid = raw_oid.decode("ascii")
            normalize_object_id(oid)
            if len(raw_size) > maximum_size_digits:
                raise PackageTreeLimitExceeded()
            if not raw_size.isdigit():
                raise ValueError("invalid Git object size")
            size_text = raw_size.decode("ascii")
            size = int(size_text, 10)
            if size < 0 or size_text != str(size):
                raise ValueError("non-canonical Git object size")
            path = raw_path.decode("utf-8")
        except (PackageLayoutError, UnicodeDecodeError, ValueError) as exc:
            raise PackageRepositoryError("Git package tree is malformed") from exc
        budget.charge_file(path, size)
        entries.append(_GitTreeEntryMetadata(path=path, mode=mode, oid=oid, size=size))
    return tuple(entries)


class _RepositoryTreesMixin:
    """Package-tree capture and object construction operations."""

    def tree_for_commit(self, commit_oid: object) -> PackageTree:
        with repository_operation_lock(self.layout, exclusive=False):
            return self._tree_for_commit_locked(commit_oid)

    def _tree_for_commit_locked(self, commit_oid: object) -> PackageTree:
        commit = normalize_object_id(commit_oid)
        tree_oid = self._commit_tree_oid_locked(commit)
        limits = SITE_AI_CANDIDATE_TREE_LIMITS
        object_id_length = self._object_id_length_locked()
        listing_limit = _git_tree_listing_limit(
            limits,
            object_id_length=object_id_length,
        )
        result = self._git_bounded_stdout(
            "ls-tree",
            "-r",
            "-z",
            "--full-tree",
            "--long",
            tree_oid,
            max_stdout_bytes=listing_limit,
            tree_limit_on_stdout=True,
        )
        metadata = _git_tree_metadata(
            result.stdout,
            limits=limits,
            object_id_length=object_id_length,
        )
        del result
        payloads: dict[str, bytes] = {}
        entries: list[PackageTreeEntry] = []
        for item in metadata:
            payload = payloads.get(item.oid)
            if payload is None:
                blob = self._git_bounded_stdout(
                    "cat-file",
                    "blob",
                    item.oid,
                    max_stdout_bytes=item.size,
                    tree_limit_on_stdout=False,
                )
                payload = blob.stdout
                if len(payload) != item.size:
                    raise PackageRepositoryError(
                        "Git package blob size is inconsistent"
                    )
                payloads[item.oid] = payload
            elif len(payload) != item.size:
                raise PackageRepositoryError("Git package blob size is inconsistent")
            entries.append(
                PackageTreeEntry(path=item.path, mode=item.mode, data=payload)
            )
        return PackageTree.from_entries(entries)

    def _write_tree_locked(self, package_tree: PackageTree) -> str:
        root: _TreeNode = {}
        for entry in package_tree.entries:
            node = root
            parts = entry.path.split("/")
            for part in parts[:-1]:
                current = node.get(part)
                if isinstance(current, PackageTreeEntry):
                    raise PackageRepositoryError(
                        f"package path is both a file and directory: {part}"
                    )
                if current is None:
                    child: _TreeNode = {}
                    node[part] = child
                    node = child
                else:
                    node = current
            leaf = parts[-1]
            if leaf in node:
                raise PackageRepositoryError(
                    f"package path collides with another entry: {entry.path}"
                )
            node[leaf] = entry
        return self._write_tree_node_locked(root)

    def _write_tree_node_locked(self, node: _TreeNode) -> str:
        records: list[bytes] = []
        for name in sorted(node, key=lambda value: value.encode("utf-8")):
            value = node[name]
            encoded_name = name.encode("utf-8")
            if isinstance(value, PackageTreeEntry):
                oid = _single_line(
                    self._git(
                        "hash-object",
                        "-w",
                        "--no-filters",
                        "--stdin",
                        input_bytes=value.data,
                    ).stdout,
                    label=f"Git blob {value.path}",
                )
                normalize_object_id(oid)
                records.append(
                    f"{value.mode:o} blob {oid}\t".encode("ascii")
                    + encoded_name
                    + b"\0"
                )
            else:
                oid = self._write_tree_node_locked(value)
                records.append(
                    f"040000 tree {oid}\t".encode("ascii") + encoded_name + b"\0"
                )
        oid = _single_line(
            self._git("mktree", "-z", input_bytes=b"".join(records)).stdout,
            label="Git tree",
        )
        normalize_object_id(oid)
        return oid

    def _commit_tree_locked(
        self,
        tree_oid: str,
        *,
        parent: str | None,
        message: str,
    ) -> str:
        if not isinstance(message, str) or "\x00" in message:
            raise PackageRepositoryError("Git commit message must be text without NUL")
        arguments = ["commit-tree", tree_oid]
        if parent is not None:
            arguments.extend(("-p", parent))
        arguments.extend(("-F", "-"))
        commit = _single_line(
            self._git(
                *arguments, input_bytes=(message.rstrip("\n") + "\n").encode()
            ).stdout,
            label="Git commit",
        )
        normalize_object_id(commit)
        expected_parents = (parent,) if parent is not None else ()
        if (
            self._commit_tree_oid_locked(commit) != tree_oid
            or self._commit_parents_locked(commit) != expected_parents
        ):
            raise PackageRepositoryError("created Git commit failed verification")
        return commit
