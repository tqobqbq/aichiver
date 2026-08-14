"""Stable host-only source identity for production Site-AI qualification.

The generation report already binds the benchmark harness and the model-visible
reference snapshot.  Production qualification additionally depends on source
that is deliberately absent from that reference.  This module gives that
host-only authority one explicit, immutable identity that can be captured at
admission and rechecked through cleanup, seal transfer, and matrix reporting.

The aggregate is intentionally not a hash of concatenated file contents.  Its
v1 wire image is a domain, a fixed-width file count, and for each lexicographically
ordered entry an unsigned 64-bit path length, UTF-8 repository-relative path,
unsigned 64-bit content length, and exact content bytes.  Files are opened
component-by-component without following symlinks and are read twice from two
opens before they are admitted to the aggregate.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import struct

ACCEPTANCE_SOURCE_SET_PROFILE = "webarchiver-site-ai-acceptance-source-set-v2"

# This is a code-owned manifest, not an import-discovery result.  Import closure
# discovery is environment-dependent and can silently omit lazy authority.
# Keep the list sorted so the framed identity is stable on every platform.
ACCEPTANCE_SOURCE_SET_REQUIRED_PATHS: tuple[str, ...] = (
    "alembic.ini",
    "migrations/env.py",
    "migrations/versions/0001_fresh_schema.py",
    "scripts/benchmark_site_ai_real_generation.py",
    "scripts/site_packages/0/lifecycle.py",
    "scripts/site_packages/0/router.py",
    "src/webarchiver/application/archive_capture.py",
    "src/webarchiver/application/crawl_plans.py",
    "src/webarchiver/application/runtime_settings.py",
    "src/webarchiver/artifact_identity.py",
    "src/webarchiver/capture/base.py",
    "src/webarchiver/capture/contracts.py",
    "src/webarchiver/capture/escalation/proxy_pool.py",
    "src/webarchiver/capture/escalation/session.py",
    "src/webarchiver/capture/global_politeness.py",
    "src/webarchiver/capture/network_policy.py",
    "src/webarchiver/capture/persistence.py",
    "src/webarchiver/capture/playwright_capture.py",
    "src/webarchiver/capture/playwright_navigation.py",
    "src/webarchiver/capture/politeness.py",
    "src/webarchiver/capture/proxy_context.py",
    "src/webarchiver/capture/request_cost.py",
    "src/webarchiver/capture/requests_capture.py",
    "src/webarchiver/db/bootstrap.py",
    "src/webarchiver/db/codebooks.py",
    "src/webarchiver/db/concurrency.py",
    "src/webarchiver/db/enums.py",
    "src/webarchiver/db/model_base.py",
    "src/webarchiver/db/model_captures.py",
    "src/webarchiver/db/model_codes.py",
    "src/webarchiver/db/model_console.py",
    "src/webarchiver/db/model_frontier.py",
    "src/webarchiver/db/model_site_ai.py",
    "src/webarchiver/db/models.py",
    "src/webarchiver/db/postgres_target.py",
    "src/webarchiver/db/roles.py",
    "src/webarchiver/db/session.py",
    "src/webarchiver/http_content_type.py",
    "src/webarchiver/integer_limits.py",
    "src/webarchiver/paths.py",
    "src/webarchiver/request_identity.py",
    "src/webarchiver/route_packages/execution_context.py",
    "src/webarchiver/route_packages/gates.py",
    "src/webarchiver/route_packages/postgres_gates.py",
    "src/webarchiver/route_packages/routing.py",
    "src/webarchiver/scheduler/domain_identity.py",
    "src/webarchiver/settings.py",
    "src/webarchiver/site_ai/acceptance_source_set.py",
    "src/webarchiver/site_ai/agent_workflow_adapter.py",
    "src/webarchiver/site_ai/authoring_process_resources.py",
    "src/webarchiver/site_ai/candidate_store.py",
    "src/webarchiver/site_ai/db_broker.py",
    "src/webarchiver/site_ai/db_broker_process.py",
    "src/webarchiver/site_ai/db_broker_resources.py",
    "src/webarchiver/site_ai/db_broker_transaction.py",
    "src/webarchiver/site_ai/disposable_acceptance.py",
    "src/webarchiver/site_ai/errors.py",
    "src/webarchiver/site_ai/helper_rpc.py",
    "src/webarchiver/site_ai/host_validation_qualification.py",
    "src/webarchiver/site_ai/http_cookies.py",
    "src/webarchiver/site_ai/http_worker.py",
    "src/webarchiver/site_ai/invocation_child.py",
    "src/webarchiver/site_ai/invocation_supervisor.py",
    "src/webarchiver/site_ai/lifecycle_contract.py",
    "src/webarchiver/site_ai/lifecycle_executor.py",
    "src/webarchiver/site_ai/limits.py",
    "src/webarchiver/site_ai/package_asset_lock.py",
    "src/webarchiver/site_ai/package_durability.py",
    "src/webarchiver/site_ai/package_execution.py",
    "src/webarchiver/site_ai/package_layout.py",
    "src/webarchiver/site_ai/package_releases.py",
    "src/webarchiver/site_ai/package_repository.py",
    "src/webarchiver/site_ai/package_tree.py",
    "src/webarchiver/site_ai/path_safety.py",
    "src/webarchiver/site_ai/platform_helpers.py",
    "src/webarchiver/site_ai/playwright_browser.py",
    "src/webarchiver/site_ai/production_acceptance_oracle.py",
    "src/webarchiver/site_ai/production_disposable_acceptance.py",
    "src/webarchiver/site_ai/production_disposable_fixture.py",
    "src/webarchiver/site_ai/production_disposable_guardian.py",
    "src/webarchiver/site_ai/production_trial_readback.py",
    "src/webarchiver/site_ai/router_runtime.py",
    "src/webarchiver/site_ai/rpc_budget.py",
    "src/webarchiver/site_ai/runtime_composition.py",
    "src/webarchiver/site_ai/runtime_dependencies.py",
    "src/webarchiver/site_ai/runtime_limits.py",
    "src/webarchiver/site_ai/semantic_validation.py",
    "src/webarchiver/site_ai/transaction_helper_store.py",
    "src/webarchiver/site_ai/trial_evidence_manifest.py",
    "src/webarchiver/site_ai/workflow_state.py",
    "src/webarchiver/storage/artifacts.py",
    "src/webarchiver/storage/factory.py",
    "src/webarchiver/storage/local_backend.py",
    "src/webarchiver/storage/shared.py",
    "src/webarchiver/time.py",
    "src/webarchiver/url_identity.py",
)

_DOMAIN = b"webarchiver-site-ai-acceptance-source-set-v2\x00"
_U64 = struct.Struct("!Q")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_MAX_SOURCE_FILE_BYTES = 4 * 1024 * 1024
_MAX_SOURCE_SET_BYTES = 64 * 1024 * 1024
_MAX_SOURCE_FILES = 512
_READ_CHUNK_BYTES = 64 * 1024
_EXACT_SOURCE_PATHS = (
    "alembic.ini",
    "scripts/benchmark_site_ai_real_generation.py",
    "scripts/site_packages/0/lifecycle.py",
    "scripts/site_packages/0/router.py",
)
_SOURCE_TREE_POLICIES = (
    ("migrations", frozenset({".py", ".mako"})),
    ("src", frozenset({".py"})),
)


class AcceptanceSourceSetError(RuntimeError):
    """The host-only acceptance source identity is unavailable or changed."""


@dataclass(frozen=True, slots=True)
class AcceptanceSourceEntry:
    path: str
    byte_count: int
    sha256: str

    def __post_init__(self) -> None:
        if (
            _normalized_source_path(self.path) != self.path
            or type(self.byte_count) is not int
            or not 0 < self.byte_count <= _MAX_SOURCE_FILE_BYTES
            or type(self.sha256) is not str
            or _SHA256_RE.fullmatch(self.sha256) is None
        ):
            raise ValueError("acceptance source entry is invalid")


@dataclass(frozen=True, slots=True)
class AcceptanceSourceSet:
    profile: str
    sha256: str
    file_count: int
    total_bytes: int
    entries: tuple[AcceptanceSourceEntry, ...]

    def __post_init__(self) -> None:
        paths = tuple(entry.path for entry in self.entries)
        if (
            self.profile != ACCEPTANCE_SOURCE_SET_PROFILE
            or type(self.sha256) is not str
            or _SHA256_RE.fullmatch(self.sha256) is None
            or type(self.file_count) is not int
            or self.file_count != len(self.entries)
            or not 0 < self.file_count <= _MAX_SOURCE_FILES
            or type(self.total_bytes) is not int
            or self.total_bytes != sum(entry.byte_count for entry in self.entries)
            or not 0 < self.total_bytes <= _MAX_SOURCE_SET_BYTES
            or paths != tuple(sorted(paths))
            or len(paths) != len(set(paths))
        ):
            raise ValueError("acceptance source set is invalid")


@dataclass(frozen=True, slots=True)
class _StableSource:
    payload: bytes
    identity: tuple[int, ...]


def acceptance_source_set_paths(
    repository_root: Path | None = None,
) -> tuple[str, ...]:
    """Return the complete code-owned source-tree policy projection.

    This is full-tree selection, not import discovery: every Python source
    below ``src`` and every migration source is included whether eagerly,
    lazily, or dynamically imported.  Exact non-tree execution inputs are
    added separately.
    """

    root = (
        Path(__file__).resolve(strict=True).parents[3]
        if repository_root is None
        else repository_root
    )
    first = _discover_policy_paths(root)
    second = _discover_policy_paths(root)
    if first != second:
        raise AcceptanceSourceSetError(
            "acceptance source manifest changed during discovery"
        )
    return first


def capture_acceptance_source_set() -> AcceptanceSourceSet:
    """Capture the exact current host qualification authority source set."""

    repository_root = Path(__file__).resolve(strict=True).parents[3]
    snapshot, _sources = _capture_policy_source_payloads(repository_root)
    return snapshot


def require_acceptance_source_set(
    expected_sha256: object,
) -> AcceptanceSourceSet:
    """Recompute the source set and fail closed unless it matches ``expected``."""

    if (
        type(expected_sha256) is not str
        or _SHA256_RE.fullmatch(expected_sha256) is None
    ):
        raise AcceptanceSourceSetError("acceptance source set binding is invalid")
    snapshot = capture_acceptance_source_set()
    if not secrets.compare_digest(snapshot.sha256, expected_sha256):
        raise AcceptanceSourceSetError("acceptance source set changed")
    return snapshot


def _capture_policy_source_payloads(
    repository_root: Path,
) -> tuple[AcceptanceSourceSet, tuple[tuple[str, bytes], ...]]:
    before = acceptance_source_set_paths(repository_root)
    snapshot, sources = _capture_acceptance_source_payloads(
        repository_root,
        before,
    )
    after = acceptance_source_set_paths(repository_root)
    if before != after:
        raise AcceptanceSourceSetError(
            "acceptance source manifest changed during capture"
        )
    return snapshot, sources


def _capture_acceptance_source_set(
    repository_root: Path,
    paths: tuple[str, ...],
) -> AcceptanceSourceSet:
    snapshot, _sources = _capture_acceptance_source_payloads(
        repository_root,
        paths,
    )
    return snapshot


def _capture_acceptance_source_payloads(
    repository_root: Path,
    paths: tuple[str, ...],
) -> tuple[AcceptanceSourceSet, tuple[tuple[str, bytes], ...]]:
    normalized = tuple(_normalized_source_path(path) for path in paths)
    if (
        not normalized
        or len(normalized) > _MAX_SOURCE_FILES
        or normalized != tuple(sorted(normalized))
        or len(normalized) != len(set(normalized))
    ):
        raise AcceptanceSourceSetError("acceptance source manifest is invalid")

    root_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    root_fd = -1
    try:
        root_fd = os.open(os.fspath(repository_root), root_flags)
        root_stat = os.fstat(root_fd)
        if not stat.S_ISDIR(root_stat.st_mode):
            raise OSError("source root is not a directory")

        sources: list[tuple[str, bytes]] = []
        total_bytes = 0
        for path in normalized:
            first = _read_source(root_fd, path)
            second = _read_source(root_fd, path)
            if first.identity != second.identity or first.payload != second.payload:
                raise OSError("source path changed while it was captured")
            total_bytes += len(first.payload)
            if total_bytes > _MAX_SOURCE_SET_BYTES:
                raise OSError("acceptance source set exceeds its byte bound")
            sources.append((path, first.payload))
    except (OSError, OverflowError, UnicodeError, ValueError) as exc:
        if isinstance(exc, AcceptanceSourceSetError):
            raise
        raise AcceptanceSourceSetError("acceptance source set is unavailable") from exc
    finally:
        if root_fd >= 0:
            os.close(root_fd)

    digest = hashlib.sha256()
    digest.update(_DOMAIN)
    digest.update(_U64.pack(len(sources)))
    entries: list[AcceptanceSourceEntry] = []
    for path, payload in sources:
        path_bytes = path.encode("utf-8", errors="strict")
        digest.update(_U64.pack(len(path_bytes)))
        digest.update(path_bytes)
        digest.update(_U64.pack(len(payload)))
        digest.update(payload)
        entries.append(
            AcceptanceSourceEntry(
                path=path,
                byte_count=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
            )
        )
    return (
        AcceptanceSourceSet(
            profile=ACCEPTANCE_SOURCE_SET_PROFILE,
            sha256=digest.hexdigest(),
            file_count=len(entries),
            total_bytes=total_bytes,
            entries=tuple(entries),
        ),
        tuple(sources),
    )


def _discover_policy_paths(repository_root: Path) -> tuple[str, ...]:
    paths = set(_EXACT_SOURCE_PATHS)
    try:
        for relative_root, suffixes in _SOURCE_TREE_POLICIES:
            tree_root = repository_root / relative_root
            root_metadata = tree_root.lstat()
            if not stat.S_ISDIR(root_metadata.st_mode) or stat.S_ISLNK(
                root_metadata.st_mode
            ):
                raise OSError("source policy root is not a plain directory")
            for directory, raw_directories, raw_files in os.walk(
                tree_root,
                topdown=True,
                followlinks=False,
            ):
                current = Path(directory)
                kept_directories: list[str] = []
                for name in sorted(raw_directories):
                    child = current / name
                    metadata = child.lstat()
                    if stat.S_ISLNK(metadata.st_mode):
                        raise OSError("source policy tree contains a symlink")
                    if not stat.S_ISDIR(metadata.st_mode):
                        raise OSError("source policy tree contains a non-directory")
                    if name != "__pycache__":
                        kept_directories.append(name)
                raw_directories[:] = kept_directories
                for name in sorted(raw_files):
                    child = current / name
                    metadata = child.lstat()
                    if stat.S_ISLNK(metadata.st_mode):
                        raise OSError("source policy tree contains a symlink")
                    if not stat.S_ISREG(metadata.st_mode):
                        raise OSError("source policy tree contains a special file")
                    if any(name.endswith(suffix) for suffix in suffixes):
                        paths.add(child.relative_to(repository_root).as_posix())
    except (OSError, ValueError):
        raise AcceptanceSourceSetError(
            "acceptance source policy is unavailable"
        ) from None
    normalized = tuple(sorted(_normalized_source_path(path) for path in paths))
    if (
        not set(ACCEPTANCE_SOURCE_SET_REQUIRED_PATHS).issubset(normalized)
        or len(normalized) > _MAX_SOURCE_FILES
        or len(normalized) != len(set(normalized))
    ):
        raise AcceptanceSourceSetError("acceptance source policy is incomplete")
    return normalized


def _normalized_source_path(value: object) -> str:
    if type(value) is not str or not value or "\\" in value or "\x00" in value:
        raise AcceptanceSourceSetError("acceptance source path is invalid")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or not path.parts
        or any(part in {"", ".", ".."} for part in path.parts)
        or path.as_posix() != value
    ):
        raise AcceptanceSourceSetError("acceptance source path is invalid")
    return value


def _read_source(root_fd: int, path: str) -> _StableSource:
    parts = PurePosixPath(path).parts
    directory_fd = os.dup(root_fd)
    descriptor = -1
    try:
        directory_flags = (
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        for component in parts[:-1]:
            next_fd = os.open(component, directory_flags, dir_fd=directory_fd)
            walked = os.fstat(next_fd)
            if not stat.S_ISDIR(walked.st_mode):
                os.close(next_fd)
                raise OSError("source path parent is not a directory")
            os.close(directory_fd)
            directory_fd = next_fd

        file_flags = (
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        descriptor = os.open(parts[-1], file_flags, dir_fd=directory_fd)
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_nlink != 1
            or before.st_mode & 0o022
            or not 0 < before.st_size <= _MAX_SOURCE_FILE_BYTES
        ):
            raise OSError("source is not a bounded owner-controlled regular file")
        payload = _read_descriptor(descriptor)
        os.lseek(descriptor, 0, os.SEEK_SET)
        confirmed = _read_descriptor(descriptor)
        after = os.fstat(descriptor)
        identity = _stat_identity(before)
        if (
            payload != confirmed
            or len(payload) != before.st_size
            or identity != _stat_identity(after)
        ):
            raise OSError("source changed while it was read")
        return _StableSource(payload=payload, identity=identity)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        os.close(directory_fd)


def _read_descriptor(descriptor: int) -> bytes:
    payload = bytearray()
    while len(payload) <= _MAX_SOURCE_FILE_BYTES:
        chunk = os.read(
            descriptor,
            min(
                _READ_CHUNK_BYTES,
                _MAX_SOURCE_FILE_BYTES + 1 - len(payload),
            ),
        )
        if not chunk:
            break
        payload.extend(chunk)
    if len(payload) > _MAX_SOURCE_FILE_BYTES:
        raise OSError("source exceeds its byte bound")
    return bytes(payload)


def _stat_identity(value: os.stat_result) -> tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_nlink,
        value.st_uid,
        value.st_gid,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


__all__ = [
    "ACCEPTANCE_SOURCE_SET_PROFILE",
    "ACCEPTANCE_SOURCE_SET_REQUIRED_PATHS",
    "AcceptanceSourceEntry",
    "AcceptanceSourceSet",
    "AcceptanceSourceSetError",
    "acceptance_source_set_paths",
    "capture_acceptance_source_set",
    "require_acceptance_source_set",
]
