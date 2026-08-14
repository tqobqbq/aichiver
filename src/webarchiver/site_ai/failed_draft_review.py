from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from threading import Lock, Thread, current_thread
from typing import Iterator, Mapping

from webarchiver.site_ai.admitted_run_receipt import (
    admitted_run_receipt_is_verified,
)
from webarchiver.site_ai.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CandidateVisibilityAttestationError,
    require_candidate_visibility_attestation,
)
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeError,
    normalize_tree_path,
)

REAL_GENERATION_REPORT_PROFILE = "webarchiver-site-ai-real-generation-v1"
FAILED_DRAFT_REVIEW_PROFILE = "webarchiver-site-ai-failed-draft-read-v1"
_REPORT_MAX_BYTES = 8 * 1024 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_CANDIDATE_NAME = "candidate"
_CANDIDATE_BASE_KEYS = frozenset(
    {
        "digest",
        "file_count",
        "bytes",
        "files",
        CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    }
)
_QUALITY_SIGNAL_KEYS = frozenset(
    {
        "fetch_time",
        "durable_progress",
        "deduplication",
        "periodic_entrypoint",
        "artifact_handling",
    }
)
_DATABASE_CLEANUP_PROFILE = "webarchiver-site-ai-database-cleanup-v1"
_DATABASE_CLEANUP_KEYS = frozenset(
    {
        "profile",
        "status",
        "database_absent",
        "roles_absent",
        "verified_role_count",
    }
)
_CAPABILITY_ISSUER = object()
_CAPABILITY_LOCK = Lock()
_ACTIVE_CAPABILITIES: dict["FailedDraftReadCapability", "_CapabilityState"] = {}


class FailedDraftReviewError(RuntimeError):
    """A failed report candidate cannot be admitted to read-only review."""


class FailedDraftCapabilityError(FailedDraftReviewError):
    """A read operation did not present a live failed-draft capability."""


class FailedDraftReportChanged(FailedDraftReviewError):
    """The durable report changed during failed-draft review."""


class FailedDraftSourceChanged(FailedDraftReviewError):
    """The durable failed draft changed during read-only review."""


class FailedDraftReadCapability:
    """Opaque, thread-bound authority to list or read one immutable draft."""

    __slots__ = ("_issuer",)

    def __init__(self, issuer: object = None) -> None:
        if issuer is not _CAPABILITY_ISSUER:
            raise FailedDraftCapabilityError(
                "failed-draft read capability is unavailable"
            )
        self._issuer = issuer

    def __repr__(self) -> str:
        return "<FailedDraftReadCapability>"

    def __reduce__(self) -> object:
        raise FailedDraftCapabilityError("failed-draft read capability is unavailable")


@dataclass(frozen=True, slots=True)
class FailedDraftFile:
    path: str
    mode: int
    byte_count: int
    sha256: str


@dataclass(frozen=True, slots=True)
class FailedDraftListing:
    profile: str
    candidate_digest: str
    file_count: int
    total_bytes: int
    files: tuple[FailedDraftFile, ...]


@dataclass(frozen=True, slots=True)
class _CandidateInventory:
    digest: str
    file_count: int
    total_bytes: int
    files: tuple[str, ...]

    @classmethod
    def from_tree(cls, tree: PackageTree) -> "_CandidateInventory":
        return cls(
            digest=tree.digest,
            file_count=len(tree.entries),
            total_bytes=sum(len(entry.data) for entry in tree.entries),
            files=tuple(entry.path for entry in tree.entries),
        )


@dataclass(frozen=True, slots=True)
class _LoadedReport:
    document: Mapping[str, object]
    sha256: str


@dataclass(frozen=True, slots=True)
class _CapabilityState:
    owner_thread: Thread
    report: Path
    report_sha256: str
    source: Path
    source_tree: PackageTree
    source_inventory: _CandidateInventory


@contextmanager
def open_failed_report_candidate(
    report_path: str | Path,
) -> Iterator[FailedDraftReadCapability]:
    """Open a failed, visibility-attested candidate for read-only host review.

    Admission is deliberately separate from the ``awaiting_review`` execution
    capability.  This context creates no child process, command, temporary
    executable tree, network namespace, or network authority.  It exposes no
    host path.  Its only public operations list immutable metadata or return
    immutable file bytes captured after the report, inventory, digest,
    visibility attestation, failed workflow state, and database cleanup receipt
    agree exactly.
    """

    report = Path(report_path).expanduser().absolute()
    loaded = _load_report(report)
    declaration = _require_failed_draft_report(loaded.document)
    expected = _declared_inventory(declaration)
    _require_visibility_attestation(declaration, expected)
    source = report.parent / _CANDIDATE_NAME
    before = _capture_tree_or_fixed_error(
        source,
        FailedDraftReviewError,
        "failed report candidate is not a clean package tree",
    )
    observed = _CandidateInventory.from_tree(before)
    if observed != expected:
        raise FailedDraftReviewError(
            "failed report candidate does not match its declared inventory"
        )
    state = _CapabilityState(
        owner_thread=current_thread(),
        report=report,
        report_sha256=loaded.sha256,
        source=source,
        source_tree=before,
        source_inventory=observed,
    )
    capability = _issue_capability(state)
    try:
        yield capability
    finally:
        _revoke_capability(capability)
        _require_report_unchanged(report, loaded.sha256)
        _require_source_unchanged(source, before, observed)


def list_failed_report_candidate(
    capability: FailedDraftReadCapability,
) -> FailedDraftListing:
    """List digest-bound file metadata without exposing a host path."""

    state = _lookup_capability(capability)
    _require_state_unchanged(state)
    listing = FailedDraftListing(
        profile=FAILED_DRAFT_REVIEW_PROFILE,
        candidate_digest=state.source_tree.digest,
        file_count=len(state.source_tree.entries),
        total_bytes=sum(len(entry.data) for entry in state.source_tree.entries),
        files=tuple(
            FailedDraftFile(
                path=entry.path,
                mode=entry.mode,
                byte_count=len(entry.data),
                sha256=entry.sha256,
            )
            for entry in state.source_tree.entries
        ),
    )
    _require_state_unchanged(state)
    return listing


def read_failed_report_candidate(
    capability: FailedDraftReadCapability,
    relative_path: str,
) -> bytes:
    """Return immutable bytes for one canonical declared file."""

    state = _lookup_capability(capability)
    _require_state_unchanged(state)
    try:
        normalized = normalize_tree_path(relative_path)
    except (PackageTreeError, TypeError, ValueError):
        normalized = None
    entry = next(
        (
            item
            for item in state.source_tree.entries
            if normalized is not None and item.path == normalized
        ),
        None,
    )
    if entry is None:
        raise FailedDraftReviewError("failed draft file is unavailable")
    result = bytes(entry.data)
    _require_state_unchanged(state)
    return result


def _require_failed_draft_report(
    document: Mapping[str, object],
) -> Mapping[str, object]:
    workflow = document.get("workflow")
    sections = document.get("sections")
    candidate = workflow.get(_CANDIDATE_NAME) if isinstance(workflow, dict) else None
    cleanup = sections.get("database_cleanup") if isinstance(sections, dict) else None
    ready = bool(
        admitted_run_receipt_is_verified(document)
        and document.get("uses_real_llm") is True
        and type(document.get("status")) is str
        and document.get("status") == "failed"
        and type(document.get("candidate_outcome")) is str
        and document.get("candidate_outcome") == "failed_with_audited_draft"
        and isinstance(workflow, dict)
        and type(workflow.get("status")) is str
        and workflow.get("status") == "failed"
        and isinstance(candidate, dict)
        and type(cleanup) is dict
        and set(cleanup) == _DATABASE_CLEANUP_KEYS
        and cleanup.get("profile") == _DATABASE_CLEANUP_PROFILE
        and cleanup.get("status") == "ready"
        and cleanup.get("database_absent") is True
        and cleanup.get("roles_absent") is True
        and type(cleanup.get("verified_role_count")) is int
        and cleanup.get("verified_role_count") == 4
    )
    if not ready:
        raise FailedDraftReviewError(
            "real-generation report is not ready for failed-draft review"
        )
    assert isinstance(candidate, dict)
    return candidate


def _declared_inventory(
    declaration: Mapping[str, object],
) -> _CandidateInventory:
    sealed_keys = _CANDIDATE_BASE_KEYS | {"quality_signals"}
    fallback_keys = _CANDIDATE_BASE_KEYS | {"source"}
    if set(declaration) == sealed_keys:
        signals = declaration.get("quality_signals")
        receipt_kind_valid = bool(
            type(signals) is dict
            and set(signals) == _QUALITY_SIGNAL_KEYS
            and all(type(item) is bool for item in signals.values())
        )
    elif set(declaration) == fallback_keys:
        receipt_kind_valid = (
            declaration.get("source") == "last_static_and_visibility_audited_draft"
        )
    else:
        receipt_kind_valid = False
    digest = declaration.get("digest")
    file_count = declaration.get("file_count")
    total_bytes = declaration.get("bytes")
    raw_files = declaration.get("files")
    if (
        not receipt_kind_valid
        or not isinstance(digest, str)
        or _SHA256_RE.fullmatch(digest) is None
        or type(file_count) is not int
        or file_count <= 0
        or type(total_bytes) is not int
        or total_bytes <= 0
        or not isinstance(raw_files, list)
        or len(raw_files) != file_count
        or any(not isinstance(path, str) for path in raw_files)
    ):
        raise FailedDraftReviewError("failed report candidate inventory is malformed")
    try:
        files = tuple(normalize_tree_path(path) for path in raw_files)
    except PackageTreeError:
        raise FailedDraftReviewError(
            "failed report candidate inventory is malformed"
        ) from None
    canonical = tuple(sorted(set(files), key=lambda value: value.encode("utf-8")))
    if files != canonical:
        raise FailedDraftReviewError(
            "failed report candidate inventory is not canonical"
        )
    return _CandidateInventory(
        digest=digest,
        file_count=file_count,
        total_bytes=total_bytes,
        files=files,
    )


def _require_visibility_attestation(
    declaration: Mapping[str, object],
    inventory: _CandidateInventory,
) -> None:
    try:
        require_candidate_visibility_attestation(
            declaration.get(CANDIDATE_VISIBILITY_ATTESTATION_KEY),
            candidate_digest=inventory.digest,
            file_count=inventory.file_count,
            total_bytes=inventory.total_bytes,
        )
    except CandidateVisibilityAttestationError:
        raise FailedDraftReviewError(
            "failed report candidate visibility attestation is invalid"
        ) from None


def _load_report(path: Path) -> _LoadedReport:
    payload = _read_stable_plain_file(path, max_bytes=_REPORT_MAX_BYTES)
    try:
        document = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_object_without_duplicate_keys,
        )
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise FailedDraftReviewError("real-generation report is malformed") from None
    if (
        not isinstance(document, dict)
        or document.get("profile") != REAL_GENERATION_REPORT_PROFILE
        or not isinstance(document.get("workflow"), dict)
    ):
        raise FailedDraftReviewError("real-generation report is unsupported")
    return _LoadedReport(
        document=document,
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def _issue_capability(state: _CapabilityState) -> FailedDraftReadCapability:
    capability = FailedDraftReadCapability(_CAPABILITY_ISSUER)
    with _CAPABILITY_LOCK:
        _ACTIVE_CAPABILITIES[capability] = state
    return capability


def _lookup_capability(
    capability: FailedDraftReadCapability,
) -> _CapabilityState:
    if type(capability) is not FailedDraftReadCapability:
        raise FailedDraftCapabilityError("failed-draft read capability is unavailable")
    with _CAPABILITY_LOCK:
        state = _ACTIVE_CAPABILITIES.get(capability)
    if state is None or state.owner_thread is not current_thread():
        raise FailedDraftCapabilityError("failed-draft read capability is unavailable")
    return state


def _revoke_capability(capability: FailedDraftReadCapability) -> None:
    with _CAPABILITY_LOCK:
        _ACTIVE_CAPABILITIES.pop(capability, None)


def _require_state_unchanged(state: _CapabilityState) -> None:
    _require_report_unchanged(state.report, state.report_sha256)
    _require_source_unchanged(
        state.source,
        state.source_tree,
        state.source_inventory,
    )


def _require_source_unchanged(
    source: Path,
    before: PackageTree,
    inventory: _CandidateInventory,
) -> None:
    after = _capture_tree_or_fixed_error(
        source,
        FailedDraftSourceChanged,
        "failed report candidate changed during read-only review",
    )
    if (
        after != before
        or after.digest != before.digest
        or _CandidateInventory.from_tree(after) != inventory
    ):
        raise FailedDraftSourceChanged(
            "failed report candidate changed during read-only review"
        )


def _require_report_unchanged(report: Path, expected_sha256: str) -> None:
    try:
        payload = _read_stable_plain_file(report, max_bytes=_REPORT_MAX_BYTES)
    except FailedDraftReviewError:
        payload = b""
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise FailedDraftReportChanged(
            "real-generation report changed during read-only review"
        )


def _capture_tree_or_fixed_error(
    root: Path,
    error_type: type[FailedDraftReviewError],
    message: str,
) -> PackageTree:
    try:
        return PackageTree.capture(root)
    except (OSError, PackageTreeError):
        raise error_type(message) from None


def _object_without_duplicate_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise FailedDraftReviewError(
                "real-generation report contains duplicate keys"
            )
        result[key] = value
    return result


def _read_stable_plain_file(path: Path, *, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise FailedDraftReviewError("real-generation report is unavailable") from None
    try:
        try:
            before = os.fstat(descriptor)
        except OSError:
            raise FailedDraftReviewError(
                "real-generation report changed while reading"
            ) from None
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size < 0
            or before.st_size > max_bytes
        ):
            raise FailedDraftReviewError(
                "real-generation report is not a bounded plain file"
            )
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            try:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
            except OSError:
                raise FailedDraftReviewError(
                    "real-generation report changed while reading"
                ) from None
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        try:
            after = os.fstat(descriptor)
        except OSError:
            raise FailedDraftReviewError(
                "real-generation report changed while reading"
            ) from None
        if len(payload) > max_bytes or _stat_fingerprint(after) != _stat_fingerprint(
            before
        ):
            raise FailedDraftReviewError("real-generation report changed while reading")
        try:
            visible = path.lstat()
        except OSError:
            raise FailedDraftReviewError(
                "real-generation report changed while reading"
            ) from None
        if (visible.st_dev, visible.st_ino) != (
            before.st_dev,
            before.st_ino,
        ) or _stat_fingerprint(visible) != _stat_fingerprint(before):
            raise FailedDraftReviewError("real-generation report changed while reading")
        return payload
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _stat_fingerprint(value: os.stat_result) -> tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_size,
        value.st_nlink,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


__all__ = [
    "FAILED_DRAFT_REVIEW_PROFILE",
    "FailedDraftCapabilityError",
    "FailedDraftFile",
    "FailedDraftListing",
    "FailedDraftReadCapability",
    "FailedDraftReportChanged",
    "FailedDraftReviewError",
    "FailedDraftSourceChanged",
    "list_failed_report_candidate",
    "open_failed_report_candidate",
    "read_failed_report_candidate",
]
