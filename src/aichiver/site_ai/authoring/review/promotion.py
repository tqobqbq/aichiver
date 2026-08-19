from __future__ import annotations

import hashlib
import re
import stat
from collections.abc import Iterable
from pathlib import Path

from aichiver.site_ai.authoring.review.budgets import (
    APPROVED_KNOWLEDGE_MAX_TOPICS,
    APPROVED_KNOWLEDGE_MAX_TOPIC_BYTES,
    APPROVED_KNOWLEDGE_MAX_TOTAL_BYTES,
    CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES,
    CandidateKnowledgeBudgetError,
    CandidateKnowledgeNoiseError,
    candidate_knowledge_noise_issues,
)
from aichiver.site_ai.authoring.review.paths import (
    approved_knowledge_path,
    approved_knowledge_root,
    atomic_replace_plain_file,
    ensure_plain_directory,
    ensure_plain_directory_chain,
    is_candidate_relative,
    knowledge_lock,
    knowledge_path,
    safe_approved_relative,
    safe_candidate_relative,
    safe_knowledge_relative,
    scoped_candidate_relative,
)
from aichiver.site_ai.authoring.review.snapshots import (
    ApprovedKnowledgeFile,
    ApprovedKnowledgeSnapshot,
    ApprovedKnowledgeSnapshotError,
    capture_approved_knowledge_locked,
)


APPROVED_KNOWLEDGE_ABSENT = "absent"


def write_global_knowledge(relative_path: str, content: str) -> str:
    approved = safe_knowledge_relative(relative_path)
    if is_candidate_relative(approved):
        raise ValueError(
            "candidate knowledge must be written through the apex-scoped candidate writer"
        )
    payload = str(content).encode("utf-8")
    root = approved_knowledge_root()
    ensure_plain_directory(root)
    target = approved_knowledge_path(approved)
    ensure_plain_directory_chain(root, target.parent)
    with knowledge_lock(root):
        _enforce_approved_write_budget(
            capture_approved_knowledge_locked(root),
            path=approved.as_posix(),
            payload=payload,
        )
        atomic_replace_plain_file(target, payload)
    return str(target)


def promote_candidate_knowledge(
    candidate_path: str,
    approved_path: str,
    reviewed_content: str,
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
    expected_candidate_sha256: str,
    expected_approved_sha256: str = APPROVED_KNOWLEDGE_ABSENT,
    forbidden_terms: Iterable[str] = (),
) -> str:
    """Promote one explicitly reviewed candidate topic into approved knowledge."""

    candidate = safe_candidate_relative(safe_knowledge_relative(candidate_path))
    scoped = scoped_candidate_relative(
        candidate,
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    source = knowledge_path(scoped.as_posix())
    try:
        payload = source.read_bytes()
    except FileNotFoundError as exc:
        raise ValueError("candidate knowledge topic is unavailable") from exc
    observed = hashlib.sha256(payload).hexdigest()
    expected = str(expected_candidate_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or observed != expected:
        raise ValueError("candidate knowledge topic changed during review")

    return write_reviewed_global_knowledge(
        approved_path,
        reviewed_content,
        expected_approved_sha256=expected_approved_sha256,
        forbidden_terms=forbidden_terms,
    )


def approved_knowledge_sha256(approved_path: str) -> str:
    """Return the host-review CAS state for one approved topic."""

    approved = safe_approved_relative(approved_path)
    root = approved_knowledge_root()
    ensure_plain_directory(root)
    target = approved_knowledge_path(approved)
    with knowledge_lock(root):
        return approved_topic_state(target)


def write_reviewed_global_knowledge(
    approved_path: str,
    reviewed_content: str,
    *,
    expected_approved_sha256: str,
    forbidden_terms: Iterable[str] = (),
) -> str:
    """CAS-write host-reviewed generic guidance into approved knowledge."""

    approved = safe_approved_relative(approved_path)
    expected = _normalize_approved_state(expected_approved_sha256)
    content = str(reviewed_content)
    payload = content.encode("utf-8")
    if len(payload) > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES:
        raise CandidateKnowledgeBudgetError(
            "approved topic exceeds the reviewed per-topic byte budget"
        )
    issues = candidate_knowledge_noise_issues(
        f"{approved.as_posix()}\n{content}",
        forbidden_terms=forbidden_terms,
    )
    if issues:
        raise CandidateKnowledgeNoiseError(issues)

    root = approved_knowledge_root()
    ensure_plain_directory(root)
    target = approved_knowledge_path(approved)
    ensure_plain_directory_chain(root, target.parent)
    with knowledge_lock(root):
        if approved_topic_state(target) != expected:
            raise ValueError("approved knowledge topic changed during review")
        _enforce_approved_write_budget(
            capture_approved_knowledge_locked(root),
            path=approved.as_posix(),
            payload=payload,
        )
        atomic_replace_plain_file(target, payload)
    return str(target)


def approved_topic_state(path: Path) -> str:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return APPROVED_KNOWLEDGE_ABSENT
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise ValueError("approved knowledge topic must be a plain regular file")
    if metadata.st_size > APPROVED_KNOWLEDGE_MAX_TOPIC_BYTES:
        raise ApprovedKnowledgeSnapshotError(
            "approved knowledge exceeds the per-topic snapshot byte budget"
        )
    payload = path.read_bytes()
    if len(payload) != metadata.st_size:
        raise ApprovedKnowledgeSnapshotError(
            "approved knowledge changed while it was being read"
        )
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ApprovedKnowledgeSnapshotError(
            "approved knowledge must contain valid UTF-8"
        ) from exc
    return hashlib.sha256(payload).hexdigest()


def enforce_approved_write_budget(
    snapshot: ApprovedKnowledgeSnapshot,
    *,
    path: str,
    payload: bytes,
) -> None:
    _enforce_approved_write_budget(snapshot, path=path, payload=payload)


def _normalize_approved_state(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized == APPROVED_KNOWLEDGE_ABSENT:
        return normalized
    if re.fullmatch(r"[0-9a-f]{64}", normalized) is None:
        raise ValueError("expected approved state must be absent or lowercase SHA-256")
    return normalized


def _enforce_approved_write_budget(
    snapshot: ApprovedKnowledgeSnapshot,
    *,
    path: str,
    payload: bytes,
) -> None:
    item = ApprovedKnowledgeFile(
        path=path,
        payload=payload,
        sha256=hashlib.sha256(payload).hexdigest(),
    )
    previous = snapshot.get(path)
    resulting_count = len(snapshot.files) + (0 if previous is not None else 1)
    if resulting_count > APPROVED_KNOWLEDGE_MAX_TOPICS:
        raise ApprovedKnowledgeSnapshotError(
            "approved knowledge exceeds the snapshot topic-count budget"
        )
    resulting_bytes = (
        snapshot.total_bytes
        - (0 if previous is None else previous.byte_count)
        + item.byte_count
    )
    if resulting_bytes > APPROVED_KNOWLEDGE_MAX_TOTAL_BYTES:
        raise ApprovedKnowledgeSnapshotError(
            "approved knowledge exceeds the total snapshot byte budget"
        )


__all__ = [
    "APPROVED_KNOWLEDGE_ABSENT",
    "approved_knowledge_sha256",
    "promote_candidate_knowledge",
    "write_global_knowledge",
    "write_reviewed_global_knowledge",
]
