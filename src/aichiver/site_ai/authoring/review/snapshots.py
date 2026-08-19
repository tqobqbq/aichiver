from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from aichiver.site_ai.authoring.review.budgets import (
    APPROVED_KNOWLEDGE_MAX_TOPICS,
    APPROVED_KNOWLEDGE_MAX_TOPIC_BYTES,
    APPROVED_KNOWLEDGE_MAX_TOTAL_BYTES,
    APPROVED_KNOWLEDGE_MAX_TREE_ENTRIES,
    CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX,
)
from aichiver.site_ai.authoring.review.paths import (
    GLOBAL_KNOWLEDGE_CANDIDATE_DIR,
    approved_knowledge_root,
    atomic_replace_plain_file,
    candidate_scope_root,
    ensure_plain_directory,
    knowledge_lock,
    require_candidate_knowledge_apex_domain_id,
    require_candidate_knowledge_scope_id,
    safe_approved_relative,
    safe_candidate_relative,
)


CANDIDATE_KNOWLEDGE_BASELINE_ENV = (
    "AICHIVER_SITE_AI_MCP_CANDIDATE_KNOWLEDGE_BASELINE"
)
_APPROVED_SNAPSHOT_PROFILE = b"aichiver-site-ai-approved-knowledge-v1\0"
_CANDIDATE_BASELINE_PROFILE = (
    b"aichiver-site-ai-candidate-knowledge-baseline-v1\0"
)
_CANDIDATE_BASELINE_SEAL_PROFILE = (
    "aichiver-site-ai-candidate-knowledge-baseline-seal-v1"
)
_CANDIDATE_BASELINE_SEAL_NAME = ".invocation-baseline.json"
_CANDIDATE_BASELINE_SEAL_MAX_BYTES = 64 * 1024


class ApprovedKnowledgeSnapshotError(ValueError):
    """Approved knowledge could not be captured as a bounded sealed snapshot."""


@dataclass(frozen=True, slots=True)
class CandidateKnowledgeBaseline:
    """Immutable pre-invocation candidate inventory kept outside model input."""

    apex_domain_id: int
    candidate_scope_id: str
    topics: tuple[tuple[str, str], ...]
    sha256: str

    def __post_init__(self) -> None:
        apex_domain_id = require_candidate_knowledge_apex_domain_id(
            self.apex_domain_id
        )
        scope_id = require_candidate_knowledge_scope_id(self.candidate_scope_id)
        if not isinstance(self.topics, tuple):
            raise ValueError("candidate knowledge baseline topics must be immutable")
        normalized: list[tuple[str, str]] = []
        for item in self.topics:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError("candidate knowledge baseline topic is malformed")
            path, digest = item
            if type(path) is not str or (
                safe_candidate_relative(Path(path)).as_posix() != path
            ):
                raise ValueError("candidate knowledge baseline path is not canonical")
            if type(digest) is not str or re.fullmatch(
                r"[0-9a-f]{64}", digest
            ) is None:
                raise ValueError("candidate knowledge baseline digest is invalid")
            normalized.append((path, digest))
        if (
            len(normalized) > CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX
            or normalized != sorted(normalized)
            or len({path for path, _digest in normalized}) != len(normalized)
        ):
            raise ValueError("candidate knowledge baseline is not canonical")
        expected = _candidate_knowledge_baseline_digest(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=scope_id,
            topics=tuple(normalized),
        )
        if self.sha256 != expected:
            raise ValueError("candidate knowledge baseline aggregate digest is invalid")

    @property
    def topic_count(self) -> int:
        return len(self.topics)

    def as_dict(self) -> dict[str, str]:
        return dict(self.topics)


@dataclass(frozen=True, slots=True)
class ApprovedKnowledgeFile:
    """One immutable UTF-8 approved topic captured at round start."""

    path: str
    payload: bytes
    sha256: str

    def __post_init__(self) -> None:
        normalized = safe_approved_relative(self.path).as_posix()
        if normalized != self.path:
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge snapshot path is not canonical"
            )
        if not isinstance(self.payload, bytes):
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge snapshot payload must be sealed bytes"
            )
        if len(self.payload) > APPROVED_KNOWLEDGE_MAX_TOPIC_BYTES:
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge exceeds the per-topic snapshot byte budget"
            )
        try:
            self.payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge must contain valid UTF-8"
            ) from exc
        if self.sha256 != hashlib.sha256(self.payload).hexdigest():
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge snapshot file digest is invalid"
            )

    @property
    def byte_count(self) -> int:
        return len(self.payload)


@dataclass(frozen=True, slots=True)
class ApprovedKnowledgeSnapshot:
    """Bounded file-set and bytes visible for one complete generation round."""

    files: tuple[ApprovedKnowledgeFile, ...]
    total_bytes: int
    sha256: str

    @classmethod
    def empty(cls) -> ApprovedKnowledgeSnapshot:
        files: tuple[ApprovedKnowledgeFile, ...] = ()
        return cls(
            files=files,
            total_bytes=0,
            sha256=_approved_snapshot_digest(files),
        )

    def __post_init__(self) -> None:
        if not isinstance(self.files, tuple) or not all(
            isinstance(item, ApprovedKnowledgeFile) for item in self.files
        ):
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge snapshot files must be immutable"
            )
        paths = tuple(item.path for item in self.files)
        if paths != tuple(sorted(paths)) or len(paths) != len(set(paths)):
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge snapshot file-set is not canonical"
            )
        if len(self.files) > APPROVED_KNOWLEDGE_MAX_TOPICS:
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge exceeds the snapshot topic-count budget"
            )
        observed_total = sum(item.byte_count for item in self.files)
        if observed_total != self.total_bytes:
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge snapshot total byte count is invalid"
            )
        if observed_total > APPROVED_KNOWLEDGE_MAX_TOTAL_BYTES:
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge exceeds the total snapshot byte budget"
            )
        if self.sha256 != _approved_snapshot_digest(self.files):
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge aggregate snapshot digest is invalid"
            )

    def get(self, relative_path: str) -> ApprovedKnowledgeFile | None:
        for item in self.files:
            if item.path == relative_path:
                return item
        return None


def capture_approved_knowledge_snapshot() -> ApprovedKnowledgeSnapshot:
    """Seal the approved file-set and UTF-8 bytes under the promotion lock."""

    root = approved_knowledge_root()
    ensure_plain_directory(root)
    with knowledge_lock(root):
        return capture_approved_knowledge_locked(root)


def capture_approved_knowledge_locked(root: Path) -> ApprovedKnowledgeSnapshot:
    files: list[ApprovedKnowledgeFile] = []
    total_bytes = 0
    observed_entries = 0
    directories: list[tuple[Path, bool]] = [(root, True)]
    while directories:
        directory, is_root = directories.pop()
        try:
            scanner = os.scandir(directory)
        except OSError as exc:
            raise ApprovedKnowledgeSnapshotError(
                "approved knowledge file-set is unavailable"
            ) from exc
        with scanner:
            for entry in scanner:
                if is_root and entry.name == GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name:
                    continue
                observed_entries += 1
                if observed_entries > APPROVED_KNOWLEDGE_MAX_TREE_ENTRIES:
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge exceeds the snapshot tree-entry budget"
                    )
                path = Path(entry.path)
                relative = path.relative_to(root)
                try:
                    metadata = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge file-set changed during capture"
                    ) from exc
                if stat.S_ISLNK(metadata.st_mode):
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge must not contain symlinks"
                    )
                if stat.S_ISDIR(metadata.st_mode):
                    directories.append((path, False))
                    continue
                if not stat.S_ISREG(metadata.st_mode):
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge must contain only plain files and directories"
                    )
                if path.suffix.lower() != ".md":
                    continue
                canonical = safe_approved_relative(relative.as_posix()).as_posix()
                if metadata.st_size > APPROVED_KNOWLEDGE_MAX_TOPIC_BYTES:
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge exceeds the per-topic snapshot byte budget"
                    )
                try:
                    payload = path.read_bytes()
                except OSError as exc:
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge changed while it was being captured"
                    ) from exc
                if len(payload) != metadata.st_size:
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge changed while it was being captured"
                    )
                item = ApprovedKnowledgeFile(
                    path=canonical,
                    payload=payload,
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
                files.append(item)
                total_bytes += item.byte_count
                if len(files) > APPROVED_KNOWLEDGE_MAX_TOPICS:
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge exceeds the snapshot topic-count budget"
                    )
                if total_bytes > APPROVED_KNOWLEDGE_MAX_TOTAL_BYTES:
                    raise ApprovedKnowledgeSnapshotError(
                        "approved knowledge exceeds the total snapshot byte budget"
                    )
    sealed = tuple(sorted(files, key=lambda item: item.path))
    return ApprovedKnowledgeSnapshot(
        files=sealed,
        total_bytes=total_bytes,
        sha256=_approved_snapshot_digest(sealed),
    )


def require_approved_snapshot(
    snapshot: ApprovedKnowledgeSnapshot,
) -> ApprovedKnowledgeSnapshot:
    if not isinstance(snapshot, ApprovedKnowledgeSnapshot):
        raise ApprovedKnowledgeSnapshotError(
            "approved knowledge snapshot is unavailable"
        )
    return snapshot


def candidate_knowledge_snapshot(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> dict[str, str]:
    """Return a host-only virtual-path to SHA-256 snapshot for one scope."""

    root = candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    if not root.is_dir() or root.is_symlink():
        return {}
    with knowledge_lock(root):
        return capture_candidate_knowledge_locked(root)


def capture_candidate_knowledge_baseline(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> CandidateKnowledgeBaseline:
    """Seal the exact candidate inventory present before one fresh invocation."""

    scope_id = require_candidate_knowledge_scope_id(candidate_scope_id)
    snapshot = candidate_knowledge_snapshot(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=scope_id,
    )
    return _candidate_knowledge_baseline_from_snapshot(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=scope_id,
        snapshot=snapshot,
    )


def seal_candidate_knowledge_invocation_baseline(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> CandidateKnowledgeBaseline:
    """Durably replace the host-only baseline for the next fresh invocation."""

    scope_id = require_candidate_knowledge_scope_id(candidate_scope_id)
    root = candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=scope_id,
    )
    ensure_plain_directory(root)
    with knowledge_lock(root):
        baseline = _candidate_knowledge_baseline_from_snapshot(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=scope_id,
            snapshot=capture_candidate_knowledge_locked(root),
        )
        atomic_replace_plain_file(
            root / _CANDIDATE_BASELINE_SEAL_NAME,
            _candidate_knowledge_baseline_seal_bytes(baseline),
        )
    return baseline


def load_candidate_knowledge_invocation_baseline(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> CandidateKnowledgeBaseline | None:
    """Load the latest durable fresh-invocation baseline, or fail closed."""

    scope_id = require_candidate_knowledge_scope_id(candidate_scope_id)
    root = candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=scope_id,
    )
    if not root.is_dir() or root.is_symlink():
        return None
    path = root / _CANDIDATE_BASELINE_SEAL_NAME
    with knowledge_lock(root):
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ValueError(
                "candidate knowledge baseline seal is unavailable"
            ) from exc
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_size > _CANDIDATE_BASELINE_SEAL_MAX_BYTES
        ):
            raise ValueError("candidate knowledge baseline seal is malformed")
        try:
            payload = path.read_bytes()
        except OSError as exc:
            raise ValueError(
                "candidate knowledge baseline seal is unavailable"
            ) from exc
    if len(payload) > _CANDIDATE_BASELINE_SEAL_MAX_BYTES:
        raise ValueError("candidate knowledge baseline seal is malformed")
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("candidate knowledge baseline seal is malformed") from exc
    if not isinstance(document, dict) or set(document) != {
        "profile",
        "sha256",
        "topics",
    }:
        raise ValueError("candidate knowledge baseline seal is malformed")
    if document.get("profile") != _CANDIDATE_BASELINE_SEAL_PROFILE:
        raise ValueError("candidate knowledge baseline seal profile is unsupported")
    raw_topics = document.get("topics")
    if not isinstance(raw_topics, list):
        raise ValueError("candidate knowledge baseline seal is malformed")
    topics: list[tuple[str, str]] = []
    for item in raw_topics:
        if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
            raise ValueError("candidate knowledge baseline seal is malformed")
        path_value = item.get("path")
        digest_value = item.get("sha256")
        if type(path_value) is not str or type(digest_value) is not str:
            raise ValueError("candidate knowledge baseline seal is malformed")
        topics.append((path_value, digest_value))
    baseline = CandidateKnowledgeBaseline(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=scope_id,
        topics=tuple(topics),
        sha256=str(document.get("sha256") or ""),
    )
    if payload != _candidate_knowledge_baseline_seal_bytes(baseline):
        raise ValueError("candidate knowledge baseline seal is not canonical")
    return baseline


def require_candidate_knowledge_baseline(
    baseline: CandidateKnowledgeBaseline,
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> CandidateKnowledgeBaseline:
    """Validate that a sealed baseline belongs to the requested host scope."""

    if not isinstance(baseline, CandidateKnowledgeBaseline):
        raise ValueError("sealed candidate knowledge baseline is required")
    require_candidate_knowledge_apex_domain_id(apex_domain_id)
    scope_id = require_candidate_knowledge_scope_id(candidate_scope_id)
    if (
        baseline.apex_domain_id != apex_domain_id
        or baseline.candidate_scope_id != scope_id
    ):
        raise ValueError("candidate knowledge baseline scope does not match")
    CandidateKnowledgeBaseline(
        apex_domain_id=baseline.apex_domain_id,
        candidate_scope_id=baseline.candidate_scope_id,
        topics=baseline.topics,
        sha256=baseline.sha256,
    )
    return baseline


def capture_candidate_knowledge_locked(root: Path) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*.md")):
        if path.is_symlink() or not path.is_file():
            continue
        tail = path.relative_to(root)
        try:
            virtual = safe_candidate_relative(
                Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / tail
            ).as_posix()
        except ValueError:
            continue
        snapshot[virtual] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


def current_session_candidate_paths(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
    baseline: Mapping[str, str] | None,
) -> frozenset[str]:
    """Return candidate topics created or changed after the session baseline."""

    if baseline is None:
        return frozenset()
    current = candidate_knowledge_snapshot(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    return frozenset(
        path for path, digest in current.items() if baseline.get(path) != digest
    )


def _approved_snapshot_digest(files: tuple[ApprovedKnowledgeFile, ...]) -> str:
    digest = hashlib.sha256(_APPROVED_SNAPSHOT_PROFILE)
    for item in files:
        encoded_path = item.path.encode("utf-8")
        digest.update(len(encoded_path).to_bytes(8, "big"))
        digest.update(encoded_path)
        digest.update(len(item.payload).to_bytes(8, "big"))
        digest.update(item.payload)
    return digest.hexdigest()


def _candidate_knowledge_baseline_digest(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
    topics: tuple[tuple[str, str], ...],
) -> str:
    digest = hashlib.sha256(_CANDIDATE_BASELINE_PROFILE)
    digest.update(apex_domain_id.to_bytes(8, "big", signed=True))
    encoded_scope = str(candidate_scope_id).encode("ascii")
    digest.update(len(encoded_scope).to_bytes(2, "big"))
    digest.update(encoded_scope)
    for path, topic_sha256 in topics:
        encoded_path = path.encode("utf-8")
        digest.update(len(encoded_path).to_bytes(8, "big"))
        digest.update(encoded_path)
        digest.update(bytes.fromhex(topic_sha256))
    return digest.hexdigest()


def _candidate_knowledge_baseline_from_snapshot(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
    snapshot: Mapping[str, str],
) -> CandidateKnowledgeBaseline:
    topics = tuple(
        sorted((str(path), str(digest)) for path, digest in snapshot.items())
    )
    return CandidateKnowledgeBaseline(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
        topics=topics,
        sha256=_candidate_knowledge_baseline_digest(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
            topics=topics,
        ),
    )


def _candidate_knowledge_baseline_seal_bytes(
    baseline: CandidateKnowledgeBaseline,
) -> bytes:
    return (
        json.dumps(
            {
                "profile": _CANDIDATE_BASELINE_SEAL_PROFILE,
                "sha256": baseline.sha256,
                "topics": [
                    {"path": path, "sha256": digest}
                    for path, digest in baseline.topics
                ],
            },
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


__all__ = [
    "CANDIDATE_KNOWLEDGE_BASELINE_ENV",
    "ApprovedKnowledgeFile",
    "ApprovedKnowledgeSnapshot",
    "ApprovedKnowledgeSnapshotError",
    "CandidateKnowledgeBaseline",
    "candidate_knowledge_snapshot",
    "capture_approved_knowledge_snapshot",
    "capture_candidate_knowledge_baseline",
    "current_session_candidate_paths",
    "load_candidate_knowledge_invocation_baseline",
    "require_candidate_knowledge_baseline",
    "seal_candidate_knowledge_invocation_baseline",
]
