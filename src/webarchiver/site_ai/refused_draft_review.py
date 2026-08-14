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
from webarchiver.site_ai.safe_report_projection import (
    SafeReportProjectionError,
    project_real_generation_report,
)

REAL_GENERATION_REPORT_PROFILE = "webarchiver-site-ai-real-generation-v1"
REFUSED_DRAFT_REVIEW_PROFILE = "webarchiver-site-ai-refused-draft-read-v1"
REFUSED_DRAFT_READ_MAX_BYTES = 20_000
_REPORT_MAX_BYTES = 8 * 1024 * 1024
_MAX_SIGNED_INT32 = (1 << 31) - 1
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_ROUND_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_CANDIDATE_NAME = "candidate"
_CANDIDATE_KEYS = frozenset(
    {
        "digest",
        "file_count",
        "bytes",
        "files",
        "source",
        CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    }
)
_WORKFLOW_KEYS = frozenset(
    {
        "status",
        "job_id",
        "host_validation_retries",
        "candidate",
        "generation_usage",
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
_KNOWN_KNOWLEDGE_FAILURE_KEYS = frozenset({"status", "error_kind", "message"})
_TOP_FAILURE_KEYS = frozenset(
    {
        "error_kind",
        "message",
        "failure_type",
        "failure_types",
        "failure_diagnostics",
        "invocation_trace",
        "candidate_copy_cleanup",
    }
)
_SECTION_FAILURE_KEYS = frozenset(
    {
        "error_kind",
        "message",
        "failure_type",
        "failure_types",
        "failure_diagnostics",
    }
)
_READY_SECTION_STATUSES = frozenset({"ready", "ok"})
_CAPABILITY_ISSUER = object()
_CAPABILITY_LOCK = Lock()
_ACTIVE_CAPABILITIES: dict["RefusedDraftReadCapability", "_CapabilityState"] = {}


class RefusedDraftReviewError(RuntimeError):
    """A refused report candidate cannot be admitted to read-only review."""


class RefusedDraftCapabilityError(RefusedDraftReviewError):
    """A read operation did not present a live refused-draft capability."""


class RefusedDraftReportChanged(RefusedDraftReviewError):
    """The durable refused report changed during read-only review."""


class RefusedDraftSourceChanged(RefusedDraftReviewError):
    """The durable refused draft changed during read-only review."""


class RefusedDraftReadCapability:
    """Opaque, thread-bound authority to list or read one immutable draft."""

    __slots__ = ("_issuer",)

    def __init__(self, issuer: object = None) -> None:
        if issuer is not _CAPABILITY_ISSUER:
            raise RefusedDraftCapabilityError(
                "refused-draft read capability is unavailable"
            )
        self._issuer = issuer

    def __repr__(self) -> str:
        return "<RefusedDraftReadCapability>"

    def __reduce__(self) -> object:
        raise RefusedDraftCapabilityError(
            "refused-draft read capability is unavailable"
        )


@dataclass(frozen=True, slots=True)
class RefusedDraftFile:
    path: str
    mode: int
    byte_count: int
    sha256: str


@dataclass(frozen=True, slots=True)
class RefusedDraftListing:
    profile: str
    candidate_digest: str
    file_count: int
    total_bytes: int
    files: tuple[RefusedDraftFile, ...]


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
class _RefusedDraftDeclaration:
    apex_id: int
    job_id: int
    candidate: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class _CapabilityState:
    owner_thread: Thread
    apex_id: int
    job_id: int
    report: Path
    report_sha256: str
    source: Path
    source_tree: PackageTree
    source_inventory: _CandidateInventory


@contextmanager
def open_refused_report_candidate(
    report_path: str | Path,
) -> Iterator[RefusedDraftReadCapability]:
    """Open one refusal-retained candidate for immutable host-only review.

    This authority is deliberately separate from both failed-draft review and
    the ``awaiting_review`` execution capability.  It creates no child process,
    command, temporary executable tree, network namespace, or network
    authority, and it exposes no host path.  Its public operations only list
    digest-bound metadata or return immutable bytes.
    """

    report = Path(report_path).expanduser().absolute()
    loaded = _load_report(report)
    declaration = _require_refused_draft_report(loaded.document)
    expected = _declared_inventory(declaration.candidate)
    _require_visibility_attestation(declaration.candidate, expected)
    source = report.parent / _CANDIDATE_NAME
    before = _capture_tree_or_fixed_error(
        source,
        RefusedDraftReviewError,
        "refused report candidate is not a clean package tree",
    )
    observed = _CandidateInventory.from_tree(before)
    if observed != expected:
        raise RefusedDraftReviewError(
            "refused report candidate does not match its declared inventory"
        )
    state = _CapabilityState(
        owner_thread=current_thread(),
        apex_id=declaration.apex_id,
        job_id=declaration.job_id,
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


def list_refused_report_candidate(
    capability: RefusedDraftReadCapability,
) -> RefusedDraftListing:
    """List digest-bound file metadata without exposing a host path."""

    state = _lookup_capability(capability)
    _require_state_unchanged(state)
    listing = RefusedDraftListing(
        profile=REFUSED_DRAFT_REVIEW_PROFILE,
        candidate_digest=state.source_tree.digest,
        file_count=len(state.source_tree.entries),
        total_bytes=sum(len(entry.data) for entry in state.source_tree.entries),
        files=tuple(
            RefusedDraftFile(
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


def read_refused_report_candidate(
    capability: RefusedDraftReadCapability,
    relative_path: str,
    *,
    offset: int = 0,
    max_bytes: int | None = None,
) -> bytes:
    """Return a bounded slice of one canonical immutable declared file."""

    state = _lookup_capability(capability)
    _require_state_unchanged(state)
    if type(offset) is not int or offset < 0:
        raise RefusedDraftReviewError("refused draft byte range is invalid")
    if max_bytes is not None and (
        type(max_bytes) is not int
        or max_bytes <= 0
        or max_bytes > REFUSED_DRAFT_READ_MAX_BYTES
    ):
        raise RefusedDraftReviewError("refused draft byte range is invalid")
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
        raise RefusedDraftReviewError("refused draft file is unavailable")
    if offset > len(entry.data):
        raise RefusedDraftReviewError("refused draft byte range is unavailable")
    effective_max_bytes = (
        REFUSED_DRAFT_READ_MAX_BYTES if max_bytes is None else max_bytes
    )
    end = offset + effective_max_bytes
    result = bytes(entry.data[offset:end])
    _require_state_unchanged(state)
    return result


def _require_refused_draft_report(
    document: Mapping[str, object],
) -> _RefusedDraftDeclaration:
    workflow = document.get("workflow")
    sections = document.get("sections")
    generation_usage = document.get("generation_usage")
    requested_limits = document.get("requested_limits")
    candidate = workflow.get(_CANDIDATE_NAME) if type(workflow) is dict else None
    report_envelope_valid = _valid_report_envelope(document, sections)
    ready = bool(
        admitted_run_receipt_is_verified(document)
        and report_envelope_valid
        and document.get("profile") == REAL_GENERATION_REPORT_PROFILE
        and type(document.get("round")) is str
        and _ROUND_RE.fullmatch(document["round"]) is not None
        and document.get("mode") == "run"
        and document.get("uses_real_llm") is True
        and type(document.get("model")) is str
        and bool(document.get("model"))
        and type(document.get("reasoning_effort")) is str
        and bool(document.get("reasoning_effort"))
        and type(document.get("harness_sha256")) is str
        and _SHA256_RE.fullmatch(document["harness_sha256"]) is not None
        and document.get("generation_budget_profile") == "time_only"
        and type(requested_limits) is dict
        and set(requested_limits) == {"timeout_seconds"}
        and type(requested_limits.get("timeout_seconds")) is int
        and requested_limits.get("timeout_seconds", 0) > 0
        and type(document.get("apex_id")) is int
        and 0 < document.get("apex_id", 0) <= _MAX_SIGNED_INT32
        and type(generation_usage) is dict
        and type(workflow) is dict
        and set(workflow) == _WORKFLOW_KEYS
        and workflow.get("status") == "refused"
        and type(workflow.get("job_id")) is int
        and 0 < workflow.get("job_id", 0) <= _MAX_SIGNED_INT32
        and type(workflow.get("host_validation_retries")) is int
        and workflow.get("host_validation_retries", -1) >= 0
        and type(workflow.get("generation_usage")) is dict
        and workflow.get("generation_usage") == generation_usage
        and type(candidate) is dict
        and document.get("candidate_outcome") == "refused_with_audited_draft"
        and type(sections) is dict
        and _valid_database_cleanup(sections.get("database_cleanup"))
    )
    if not ready:
        raise RefusedDraftReviewError(
            "real-generation report is not ready for refused-draft review"
        )
    assert isinstance(candidate, dict)
    apex_id = document["apex_id"]
    job_id = workflow["job_id"]
    assert type(apex_id) is int
    assert type(job_id) is int
    return _RefusedDraftDeclaration(
        apex_id=apex_id,
        job_id=job_id,
        candidate=candidate,
    )


def _valid_report_envelope(
    document: Mapping[str, object],
    sections: object,
) -> bool:
    if document.get("status") == "complete":
        return _valid_complete_report_envelope(document, sections)
    if (
        type(sections) is not dict
        or document.get("status") != "failed"
        or any(key in document for key in _TOP_FAILURE_KEYS)
    ):
        return False
    review = sections.get("candidate_knowledge_review")
    cleanup = sections.get("candidate_knowledge_cleanup")
    known_knowledge_failure = bool(
        type(review) is dict
        and set(review) == _KNOWN_KNOWLEDGE_FAILURE_KEYS
        and review.get("status") == "failed"
        and review.get("error_kind") == "RuntimeError"
        and review.get("message")
        == "candidate knowledge invocation baseline is unavailable"
    )
    if not known_knowledge_failure or cleanup is not None:
        return False
    for name, section in sections.items():
        if name == "candidate_knowledge_review":
            continue
        if (
            type(section) is not dict
            or type(section.get("status")) is not str
            or section.get("status") not in _READY_SECTION_STATUSES
            or any(key in section for key in _SECTION_FAILURE_KEYS)
        ):
            return False
    return True


def _valid_complete_report_envelope(
    document: Mapping[str, object],
    sections: object,
) -> bool:
    """Admit a normal refusal bound to its last complete validation proof.

    A refusal may deliberately retain the immutable tree audited by an earlier
    invocation.  The final refusal must name that invocation without relabeling
    it as current proof.  We therefore replay the value-free validation markers
    and require the named ordinal to be the last complete successful validation,
    while the final invocation remains complete refusal telemetry in its own
    right.
    """

    if (
        type(sections) is not dict
        or any(key in document for key in _TOP_FAILURE_KEYS)
        or any(
            type(section) is not dict
            or type(section.get("status")) is not str
            or section.get("status") not in _READY_SECTION_STATUSES
            or any(key in section for key in _SECTION_FAILURE_KEYS)
            for section in sections.values()
        )
    ):
        return False
    review = sections.get("candidate_knowledge_review")
    cleanup = sections.get("candidate_knowledge_cleanup")
    if (
        type(review) is not dict
        or review.get("status") != "ready"
        or cleanup != {"status": "ready", "removed": True}
    ):
        return False

    round_name = document.get("round")
    model = document.get("model")
    effort = document.get("reasoning_effort")
    requested_limits = document.get("requested_limits")
    timeout = (
        requested_limits.get("timeout_seconds")
        if type(requested_limits) is dict
        else None
    )
    if (
        type(round_name) is not str
        or type(model) is not str
        or type(effort) is not str
        or type(timeout) is not int
    ):
        return False
    try:
        projected = project_real_generation_report(
            document,
            expected_round=round_name,
            expected_model=model,
            expected_effort=effort,
            expected_timeout_seconds=timeout,
        )
    except (SafeReportProjectionError, ValueError):
        return False
    run = projected.get("run")
    workflow = projected.get("workflow")
    usage = projected.get("generation_usage")
    invocations = usage.get("invocations") if type(usage) is dict else None
    if not isinstance(invocations, list) or not invocations:
        return False
    final = invocations[-1]
    ordinal = final.get("ordinal") if type(final) is dict else None
    last_audited = (
        final.get("last_audited_candidate_invocation_index")
        if type(final) is dict
        else None
    )
    closure = final.get("closure") if type(final) is dict else None
    closure_events = closure.get("events") if type(closure) is dict else None
    last_successful_validation = _last_successful_validation_ordinal(invocations)
    referenced = (
        invocations[last_audited - 1]
        if type(last_audited) is int and 0 < last_audited <= len(invocations)
        else None
    )
    expected_referenced_disposition = "refused" if last_audited == ordinal else "ready"
    final_closure_matches_retention = bool(
        type(closure) is dict
        and type(closure_events) is list
        and (
            (
                last_audited == ordinal
                and closure.get("state") == "terminal_only"
                and len(closure_events) == 1
                and closure_events[0].get("transition") == "first_validation_succeeded"
            )
            or (
                type(last_audited) is int
                and type(ordinal) is int
                and last_audited < ordinal
                and closure.get("state") == "open"
                and closure_events == []
            )
        )
    )
    return bool(
        type(run) is dict
        and run.get("status") == "complete"
        and run.get("candidate_outcome") == "refused_with_audited_draft"
        and type(workflow) is dict
        and workflow.get("status") == "refused"
        and projected.get("generation_usage_status") == "valid"
        and type(usage) is dict
        and usage.get("telemetry_complete") is True
        and type(ordinal) is int
        and ordinal == len(invocations)
        and final.get("disposition") == "refused"
        and final.get("refusal_reason_code") == "authoring_agent_refused"
        and type(last_audited) is int
        and last_audited == last_successful_validation
        and type(referenced) is dict
        and referenced.get("disposition") == expected_referenced_disposition
        and final.get("complete") is True
        and final.get("usage_delta_complete") is True
        and final.get("tool_events_complete") is True
        and final.get("closure_complete") is True
        and type(final.get("delivery")) is dict
        and final["delivery"].get("complete") is True
        and final_closure_matches_retention
    )


def _last_successful_validation_ordinal(invocations: list[object]) -> int | None:
    """Return the last ordinal carrying complete successful validation proof."""

    result: int | None = None
    for ordinal, invocation in enumerate(invocations, start=1):
        if _is_complete_successful_validation(invocation, ordinal=ordinal):
            result = ordinal
    return result


def _is_complete_successful_validation(
    invocation: object,
    *,
    ordinal: int,
) -> bool:
    if type(invocation) is not dict or invocation.get("ordinal") != ordinal:
        return False
    delivery = invocation.get("delivery")
    tool_events = invocation.get("tool_events")
    closure = invocation.get("closure")
    closure_events = closure.get("events") if type(closure) is dict else None
    if (
        invocation.get("complete") is not True
        or invocation.get("usage_delta_complete") is not True
        or invocation.get("tool_events_complete") is not True
        or invocation.get("closure_complete") is not True
        or type(delivery) is not dict
        or delivery.get("complete") is not True
        or type(tool_events) is not list
        or type(closure) is not dict
        or closure.get("state") != "terminal_only"
        or type(closure_events) is not list
        or len(closure_events) != 1
    ):
        return False
    closure_event = closure_events[0]
    sequence = closure_event.get("sequence") if type(closure_event) is dict else None
    if (
        type(sequence) is not int
        or closure_event.get("transition") != "first_validation_succeeded"
    ):
        return False
    matching = [
        event
        for event in tool_events
        if type(event) is dict and event.get("sequence") == sequence
    ]
    return bool(
        len(matching) == 1
        and matching[0].get("tool_name") == "validate_candidate"
        and matching[0].get("failed") is False
        and matching[0].get("reason_code") == "ok"
    )


def _valid_database_cleanup(cleanup: object) -> bool:
    return bool(
        type(cleanup) is dict
        and set(cleanup) == _DATABASE_CLEANUP_KEYS
        and cleanup.get("profile") == _DATABASE_CLEANUP_PROFILE
        and cleanup.get("status") == "ready"
        and cleanup.get("database_absent") is True
        and cleanup.get("roles_absent") is True
        and type(cleanup.get("verified_role_count")) is int
        and cleanup.get("verified_role_count") == 4
    )


def _declared_inventory(
    declaration: Mapping[str, object],
) -> _CandidateInventory:
    digest = declaration.get("digest")
    file_count = declaration.get("file_count")
    total_bytes = declaration.get("bytes")
    raw_files = declaration.get("files")
    if (
        set(declaration) != _CANDIDATE_KEYS
        or declaration.get("source") != "last_static_and_visibility_audited_draft"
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
        raise RefusedDraftReviewError("refused report candidate inventory is malformed")
    try:
        files = tuple(normalize_tree_path(path) for path in raw_files)
    except PackageTreeError:
        raise RefusedDraftReviewError(
            "refused report candidate inventory is malformed"
        ) from None
    canonical = tuple(sorted(set(files), key=lambda value: value.encode("utf-8")))
    if files != canonical:
        raise RefusedDraftReviewError(
            "refused report candidate inventory is not canonical"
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
        raise RefusedDraftReviewError(
            "refused report candidate visibility attestation is invalid"
        ) from None


def _load_report(path: Path) -> _LoadedReport:
    payload = _read_stable_plain_file(path, max_bytes=_REPORT_MAX_BYTES)
    try:
        document = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_object_without_duplicate_keys,
        )
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RefusedDraftReviewError("real-generation report is malformed") from None
    if (
        not isinstance(document, dict)
        or document.get("profile") != REAL_GENERATION_REPORT_PROFILE
        or not isinstance(document.get("workflow"), dict)
    ):
        raise RefusedDraftReviewError("real-generation report is unsupported")
    return _LoadedReport(
        document=document,
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def _issue_capability(state: _CapabilityState) -> RefusedDraftReadCapability:
    capability = RefusedDraftReadCapability(_CAPABILITY_ISSUER)
    with _CAPABILITY_LOCK:
        _ACTIVE_CAPABILITIES[capability] = state
    return capability


def _lookup_capability(
    capability: RefusedDraftReadCapability,
) -> _CapabilityState:
    if type(capability) is not RefusedDraftReadCapability:
        raise RefusedDraftCapabilityError(
            "refused-draft read capability is unavailable"
        )
    with _CAPABILITY_LOCK:
        state = _ACTIVE_CAPABILITIES.get(capability)
    if state is None or state.owner_thread is not current_thread():
        raise RefusedDraftCapabilityError(
            "refused-draft read capability is unavailable"
        )
    return state


def _revoke_capability(capability: RefusedDraftReadCapability) -> None:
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
        RefusedDraftSourceChanged,
        "refused report candidate changed during read-only review",
    )
    if (
        after != before
        or after.digest != before.digest
        or _CandidateInventory.from_tree(after) != inventory
    ):
        raise RefusedDraftSourceChanged(
            "refused report candidate changed during read-only review"
        )


def _require_report_unchanged(report: Path, expected_sha256: str) -> None:
    try:
        payload = _read_stable_plain_file(report, max_bytes=_REPORT_MAX_BYTES)
    except RefusedDraftReviewError:
        payload = b""
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise RefusedDraftReportChanged(
            "real-generation report changed during read-only review"
        )


def _capture_tree_or_fixed_error(
    root: Path,
    error_type: type[RefusedDraftReviewError],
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
            raise RefusedDraftReviewError(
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
        raise RefusedDraftReviewError("real-generation report is unavailable") from None
    try:
        try:
            before = os.fstat(descriptor)
        except OSError:
            raise RefusedDraftReviewError(
                "real-generation report changed while reading"
            ) from None
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size < 0
            or before.st_size > max_bytes
        ):
            raise RefusedDraftReviewError(
                "real-generation report is not a bounded plain file"
            )
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            try:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
            except OSError:
                raise RefusedDraftReviewError(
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
            raise RefusedDraftReviewError(
                "real-generation report changed while reading"
            ) from None
        if len(payload) > max_bytes or _stat_fingerprint(after) != _stat_fingerprint(
            before
        ):
            raise RefusedDraftReviewError(
                "real-generation report changed while reading"
            )
        try:
            visible = path.lstat()
        except OSError:
            raise RefusedDraftReviewError(
                "real-generation report changed while reading"
            ) from None
        if (visible.st_dev, visible.st_ino) != (
            before.st_dev,
            before.st_ino,
        ) or _stat_fingerprint(visible) != _stat_fingerprint(before):
            raise RefusedDraftReviewError(
                "real-generation report changed while reading"
            )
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
    "REFUSED_DRAFT_REVIEW_PROFILE",
    "REFUSED_DRAFT_READ_MAX_BYTES",
    "RefusedDraftCapabilityError",
    "RefusedDraftFile",
    "RefusedDraftListing",
    "RefusedDraftReadCapability",
    "RefusedDraftReportChanged",
    "RefusedDraftReviewError",
    "RefusedDraftSourceChanged",
    "list_refused_report_candidate",
    "open_refused_report_candidate",
    "read_refused_report_candidate",
]
