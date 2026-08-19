"""Pure read-side validation for immutable package releases."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
import re
import stat

from aichiver.site_ai.package.layout import (
    PackageLayout,
    PackageLayoutError,
    nondefault_package_id,
    normalize_object_id,
)
from aichiver.site_ai.package.tree import (
    PackageTree,
    PackageTreeEntry,
    PackageTreeError,
)
from aichiver.site_ai.source.contracts import (
    PackageReleaseError,
    PackageReleaseReadError,
    RuntimeSnapshot,
)

COMPLETE_MARKER = "COMPLETE"
DEFAULT_DEPLOYMENT_PROFILE = "site-ai-package-zero-deployment-v1"
DEFAULT_POINTER_PROFILE = "site-ai-package-zero-pointer-v1"
POINTER_PROFILE = "site-ai-package-runtime-pointer-v1"
RELEASE_MANIFEST = "release.json"
RELEASE_PROFILE = "site-ai-package-release-v1"

_METADATA_MAX_BYTES = 64 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class VerifiedRelease:
    snapshot: RuntimeSnapshot
    tree: PackageTree


def read_runtime_pointer(
    layout: PackageLayout,
    package_id: object,
) -> tuple[bytes, dict[str, object]]:
    package = nondefault_package_id(package_id)
    raw = read_plain_file(layout.pointer(package), allow_missing=True)
    try:
        pointer = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageReleaseError("runtime pointer is invalid") from exc
    expected_keys = {
        "profile",
        "package_id",
        "commit_oid",
        "tree_oid",
        "candidate_digest",
        "release",
    }
    if (
        not isinstance(pointer, dict)
        or set(pointer) != expected_keys
        or canonical_json(pointer) != raw
        or pointer.get("profile") != POINTER_PROFILE
        or pointer.get("package_id") != package
    ):
        raise PackageReleaseError("runtime pointer shape is invalid")
    commit = object_id(pointer.get("commit_oid"), label="runtime pointer commit")
    object_id(pointer.get("tree_oid"), label="runtime pointer tree")
    sha256_digest(pointer.get("candidate_digest"), label="runtime pointer digest")
    expected_relative = layout.release(package, commit).relative_to(
        layout.runtime
    ).as_posix()
    if pointer.get("release") != expected_relative:
        raise PackageReleaseError("runtime pointer release path is invalid")
    return raw, pointer


def read_default_pointer(layout: PackageLayout) -> tuple[bytes, dict[str, object]]:
    raw = read_plain_file(layout.default_deployment_pointer, allow_missing=True)
    try:
        pointer = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageReleaseError("Package 0 deployment pointer is invalid") from exc
    if (
        not isinstance(pointer, dict)
        or set(pointer)
        != {"profile", "package_id", "source_digest", "deployment"}
        or canonical_json(pointer) != raw
        or pointer.get("profile") != DEFAULT_POINTER_PROFILE
        or pointer.get("package_id") != 0
    ):
        raise PackageReleaseError("Package 0 deployment pointer shape is invalid")
    digest = sha256_digest(
        pointer.get("source_digest"),
        label="Package 0 deployment pointer digest",
    )
    expected_relative = layout.default_deployment(digest).relative_to(
        layout.runtime
    ).as_posix()
    if pointer.get("deployment") != expected_relative:
        raise PackageReleaseError("Package 0 deployment pointer path is invalid")
    return raw, pointer


def verify_release_files(
    layout: PackageLayout,
    *,
    package_id: object,
    commit_oid: object,
    expected_digest: object | None = None,
) -> VerifiedRelease:
    package = nondefault_package_id(package_id)
    commit = object_id(commit_oid, label="release commit")
    root = layout.release(package, commit)
    require_plain_directory(root, label="runtime release")
    manifest_bytes = read_plain_file(root / RELEASE_MANIFEST)
    try:
        manifest = json.loads(manifest_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageReleaseError("runtime release manifest is invalid") from exc
    expected_keys = {
        "profile",
        "package_id",
        "commit_oid",
        "tree_oid",
        "candidate_digest",
    }
    if not isinstance(manifest, dict) or set(manifest) != expected_keys:
        raise PackageReleaseError("runtime release manifest shape is invalid")
    if canonical_json(manifest) != manifest_bytes:
        raise PackageReleaseError("runtime release manifest is not canonical")
    if (
        manifest.get("profile") != RELEASE_PROFILE
        or manifest.get("package_id") != package
        or manifest.get("commit_oid") != commit
    ):
        raise PackageReleaseError("runtime release manifest identity is invalid")
    tree_oid = object_id(manifest.get("tree_oid"), label="release tree")
    digest = sha256_digest(
        manifest.get("candidate_digest"),
        label="runtime release digest",
    )
    if expected_digest is not None and digest != sha256_digest(
        expected_digest,
        label="expected release digest",
    ):
        raise PackageReleaseError("runtime release digest does not match expected")
    if read_plain_file(root / COMPLETE_MARKER) != complete_bytes(manifest_bytes):
        raise PackageReleaseError("runtime release complete marker is invalid")
    source = root / "source"
    require_plain_directory(source, label="runtime release source")
    require_read_only_release_tree(root)
    try:
        tree = PackageTree.capture(source)
    except PackageTreeError as exc:
        raise PackageReleaseError("runtime release source is invalid") from exc
    if tree.digest != digest:
        raise PackageReleaseError("runtime release source digest is invalid")
    return VerifiedRelease(
        RuntimeSnapshot(package, source, digest, commit, tree_oid),
        tree,
    )


def verify_default_deployment(
    layout: PackageLayout,
    digest_value: object,
) -> RuntimeSnapshot:
    digest = sha256_digest(digest_value, label="Package 0 deployment digest")
    root = layout.default_deployment(digest)
    require_plain_directory(root, label="Package 0 deployment")
    manifest_bytes = read_plain_file(root / RELEASE_MANIFEST)
    try:
        manifest = json.loads(manifest_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageReleaseError("Package 0 deployment manifest is invalid") from exc
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"profile", "package_id", "source_digest"}
        or canonical_json(manifest) != manifest_bytes
        or manifest.get("profile") != DEFAULT_DEPLOYMENT_PROFILE
        or manifest.get("package_id") != 0
        or manifest.get("source_digest") != digest
    ):
        raise PackageReleaseError("Package 0 deployment manifest shape is invalid")
    if read_plain_file(root / COMPLETE_MARKER) != complete_bytes(manifest_bytes):
        raise PackageReleaseError("Package 0 deployment marker is invalid")
    source = root / "source"
    require_plain_directory(source, label="Package 0 deployment source")
    require_read_only_release_tree(root)
    try:
        observed_digest = PackageTree.capture(source).digest
    except PackageTreeError as exc:
        raise PackageReleaseError("Package 0 deployment source is invalid") from exc
    if observed_digest != digest:
        raise PackageReleaseError("Package 0 deployment source digest is invalid")
    return RuntimeSnapshot(0, source, digest, None, None)


def canonical_json(payload: dict[str, object]) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def complete_bytes(manifest_bytes: bytes) -> bytes:
    return (hashlib.sha256(manifest_bytes).hexdigest() + "\n").encode("ascii")


def object_id(value: object, *, label: str) -> str:
    try:
        return normalize_object_id(value)
    except PackageLayoutError as exc:
        raise PackageReleaseError(f"{label} is invalid") from exc


def sha256_digest(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise PackageReleaseError(f"{label} is invalid")
    return value


def read_plain_file(path: Path, *, allow_missing: bool = False) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        if allow_missing:
            raise
        raise PackageReleaseError(f"runtime metadata is missing: {path}") from None
    except OSError as exc:
        raise PackageReleaseReadError(
            f"runtime metadata is unavailable: {path}"
        ) from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise PackageReleaseError(
                f"runtime metadata is not a regular file: {path}"
            )
        if before.st_size > _METADATA_MAX_BYTES:
            raise PackageReleaseError(f"runtime metadata is too large: {path}")
        chunks: list[bytes] = []
        remaining = _METADATA_MAX_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
    except PackageReleaseError:
        raise
    except OSError as exc:
        raise PackageReleaseReadError(
            f"runtime metadata cannot be read: {path}"
        ) from exc
    finally:
        os.close(descriptor)
    if len(payload) > _METADATA_MAX_BYTES:
        raise PackageReleaseError(f"runtime metadata is too large: {path}")
    if metadata_fingerprint(after) != metadata_fingerprint(before) or len(
        payload
    ) != before.st_size:
        raise PackageReleaseReadError(f"runtime metadata changed while reading: {path}")
    return payload


def metadata_fingerprint(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def require_plain_directory(path: Path, *, label: str) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        raise PackageReleaseError(f"{label} is missing: {path}") from None
    except OSError as exc:
        raise PackageReleaseReadError(f"{label} is unavailable: {path}") from exc
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise PackageReleaseError(f"{label} is not a plain directory: {path}")


def require_read_only_release_tree(root: Path) -> None:
    try:
        paths = (root, *root.rglob("*"))
    except OSError as exc:
        raise PackageReleaseReadError(
            "runtime release tree cannot be enumerated"
        ) from exc
    for path in paths:
        try:
            metadata = path.lstat()
        except OSError as exc:
            raise PackageReleaseReadError(
                "runtime release entry cannot be inspected"
            ) from exc
        if stat.S_ISLNK(metadata.st_mode):
            raise PackageReleaseError(f"runtime release contains a symlink: {path}")
        parts = path.relative_to(root).parts
        if parts and parts[0] not in {
            "source",
            RELEASE_MANIFEST,
            COMPLETE_MARKER,
        }:
            raise PackageReleaseError("runtime release contains an unknown entry")
        if len(parts) > 1 and parts[0] != "source":
            raise PackageReleaseError("runtime release metadata is not a file")
        mode = stat.S_IMODE(metadata.st_mode)
        if stat.S_ISDIR(metadata.st_mode):
            if parts and parts[0] != "source":
                raise PackageReleaseError("runtime release metadata is not a file")
            if mode != 0o555:
                raise PackageReleaseError(
                    "runtime release directory permissions are not canonical"
                )
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise PackageReleaseError(
                f"runtime release contains a special entry: {path}"
            )
        expected_modes = {0o444, 0o555} if parts[:1] == ("source",) else {0o444}
        if mode not in expected_modes:
            raise PackageReleaseError(
                "runtime release file permissions are not canonical"
            )


def git_tree_oid(tree: PackageTree, *, object_id_length: int) -> str:
    """Recompute the Git tree identity without exposing a Git write command."""

    algorithm = {40: "sha1", 64: "sha256"}.get(object_id_length)
    if algorithm is None:
        raise PackageReleaseError("accepted Git object id width is unsupported")
    root: dict[str, object] = {}
    for entry in tree.entries:
        node = root
        parts = entry.path.split("/")
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                raise PackageReleaseError("runtime release tree is malformed")
            node = child
        if parts[-1] in node:
            raise PackageReleaseError("runtime release tree is malformed")
        node[parts[-1]] = entry
    return _tree_node_oid(root, algorithm=algorithm)


def _tree_node_oid(node: dict[str, object], *, algorithm: str) -> str:
    records: list[bytes] = []
    ordered = sorted(
        node.items(),
        key=lambda item: (
            item[0] + ("/" if isinstance(item[1], dict) else "")
        ).encode("utf-8"),
    )
    for name, value in ordered:
        if isinstance(value, dict):
            mode = b"40000"
            oid = _tree_node_oid(value, algorithm=algorithm)
        else:
            if not isinstance(value, PackageTreeEntry):
                raise PackageReleaseError("runtime release tree is malformed")
            mode = f"{value.mode:o}".encode("ascii")
            oid = _git_object_oid("blob", value.data, algorithm=algorithm)
        records.append(
            mode
            + b" "
            + name.encode("utf-8")
            + b"\0"
            + bytes.fromhex(oid)
        )
    return _git_object_oid("tree", b"".join(records), algorithm=algorithm)


def _git_object_oid(kind: str, payload: bytes, *, algorithm: str) -> str:
    framed = f"{kind} {len(payload)}\0".encode("ascii") + payload
    return hashlib.new(algorithm, framed).hexdigest()


__all__ = [
    "COMPLETE_MARKER",
    "DEFAULT_DEPLOYMENT_PROFILE",
    "DEFAULT_POINTER_PROFILE",
    "POINTER_PROFILE",
    "RELEASE_MANIFEST",
    "RELEASE_PROFILE",
    "VerifiedRelease",
    "canonical_json",
    "complete_bytes",
    "git_tree_oid",
    "metadata_fingerprint",
    "object_id",
    "read_default_pointer",
    "read_plain_file",
    "read_runtime_pointer",
    "require_plain_directory",
    "require_read_only_release_tree",
    "sha256_digest",
    "verify_default_deployment",
    "verify_release_files",
]
