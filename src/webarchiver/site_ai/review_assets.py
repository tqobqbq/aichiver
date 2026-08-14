from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Mapping

import fcntl

from webarchiver.paths import scripts_root, site_packages_root_in


GLOBAL_KNOWLEDGE_DIR = Path("knowledge")
GLOBAL_KNOWLEDGE_INDEX = GLOBAL_KNOWLEDGE_DIR / "index.md"
GLOBAL_KNOWLEDGE_CANDIDATE_DIR = GLOBAL_KNOWLEDGE_DIR / "candidate"
_KNOWLEDGE_SCOPES = frozenset({"approved", "candidate", "all"})
_CANDIDATE_APEX_PREFIX = "apex-"
_CANDIDATE_SCOPE_PREFIX = "scope-"
_CANDIDATE_SCOPE_ID_RE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,94}[a-z0-9])?\Z"
)
CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES = 8 * 1024
CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX = 8
CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX = 32 * 1024
APPROVED_KNOWLEDGE_MAX_TOPIC_BYTES = 64 * 1024
APPROVED_KNOWLEDGE_MAX_TOPICS = 512
APPROVED_KNOWLEDGE_MAX_TOTAL_BYTES = 8 * 1024 * 1024
APPROVED_KNOWLEDGE_MAX_TREE_ENTRIES = 4096
APPROVED_KNOWLEDGE_ABSENT = "absent"
_APPROVED_SNAPSHOT_PROFILE = b"webarchiver-site-ai-approved-knowledge-v1\0"
_CANDIDATE_BASELINE_PROFILE = (
    b"webarchiver-site-ai-candidate-knowledge-baseline-v1\0"
)
_CANDIDATE_BASELINE_SEAL_PROFILE = (
    "webarchiver-site-ai-candidate-knowledge-baseline-seal-v1"
)
_CANDIDATE_BASELINE_SEAL_NAME = ".invocation-baseline.json"
_CANDIDATE_BASELINE_SEAL_MAX_BYTES = 64 * 1024
CANDIDATE_KNOWLEDGE_BASELINE_ENV = (
    "WEBARCHIVER_SITE_AI_MCP_CANDIDATE_KNOWLEDGE_BASELINE"
)
_CANDIDATE_NOISE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "literal_url",
        re.compile(
            r"(?ix)(?:"
            r"\b(?:https?|wss?)://|(?:^|[\s<(])www\."
            r"|(?<!\w)/(?:[\w.-]+/)+[\w{}*?=&.%:+~-]+"
            r")"
        ),
    ),
    (
        "run_specific_identifier",
        re.compile(
            r"(?ix)(?:"
            r"\b(?:capture|artifact|apex|package|script|run|post|thread|user|work|item|entity)"
            r"[\s_-]*(?:id\s*)?(?:[:=#]\s*)?[0-9][a-z0-9_-]*\b"
            r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b"
            r")"
        ),
    ),
    (
        "literal_selector",
        re.compile(
            r"(?ix)(?:"
            r"\b(?:css[\s_-]*|xpath[\s_-]*)?selector\s*[:=]\s*\S+"
            r"|`(?:[#.][a-z_][\w-]*(?:[ >+~:\[].*)?|//[a-z*][^`]*)`"
            r")"
        ),
    ),
    (
        "run_specific_timestamp",
        re.compile(r"\b20\d{2}-[01]\d-[0-3]\d(?:[T ][0-2]\d:[0-5]\d(?::[0-6]\d(?:\.\d+)?)?Z?)?\b"),
    ),
    (
        "transient_run_log",
        re.compile(
            r"(?i)\b(?:this|current|previous)\s+(?:run|session|attempt)\b|"
            r"\b(?:one[ -]off|transient)\s+(?:error|failure|fault)\b"
        ),
    ),
)


class CandidateKnowledgeNoiseError(ValueError):
    """A candidate contains current-site or current-run details, not reusable guidance."""

    def __init__(self, issues: Iterable[str]) -> None:
        self.issues = tuple(dict.fromkeys(str(issue) for issue in issues if str(issue)))
        super().__init__(
            "candidate knowledge must contain reusable cross-site or site-type principles; "
            f"remove these noise classes: {', '.join(self.issues)}"
        )


class CandidateKnowledgeBudgetError(ValueError):
    """One apex's unreviewed candidate library exceeded a bounded budget."""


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
        if type(self.apex_domain_id) is not int or self.apex_domain_id <= 0:
            raise ValueError("candidate knowledge baseline requires a positive apex id")
        apex_domain_id = self.apex_domain_id
        scope_id = require_candidate_knowledge_scope_id(self.candidate_scope_id)
        if not isinstance(self.topics, tuple):
            raise ValueError("candidate knowledge baseline topics must be immutable")
        normalized: list[tuple[str, str]] = []
        for item in self.topics:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError("candidate knowledge baseline topic is malformed")
            path, digest = item
            if type(path) is not str or (
                _safe_candidate_relative(Path(path)).as_posix() != path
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
        normalized = _safe_approved_relative(self.path).as_posix()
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


def list_global_knowledge(
    *,
    scope: str = "approved",
    candidate_apex_domain_id: int | None = None,
    candidate_scope_id: str | None = None,
    prefix: str | None = None,
    approved_snapshot: ApprovedKnowledgeSnapshot | None = None,
) -> list[dict[str, object]]:
    """List markdown knowledge metadata without loading file contents.

    Approved files live at the knowledge root (including ``index.md``). Model
    writes are confined to an apex-private physical directory under
    ``candidate/``. Scoped callers see only the stable virtual
    categorized ``candidate/principles/**`` or ``candidate/site-types/**``
    paths, so neither another apex's notes nor the storage namespace leak into
    a model prompt. ``prefix`` is scope-relative:
    for example, ``site-types/forums`` selects that topic directory in both
    approved and current-apex candidate views without exposing storage paths.
    """
    normalized_scope = str(scope or "approved").strip().lower()
    if normalized_scope not in _KNOWLEDGE_SCOPES:
        raise ValueError("knowledge scope must be approved, candidate, or all")
    if normalized_scope in {"candidate", "all"}:
        if candidate_apex_domain_id is None:
            raise ValueError("candidate knowledge listing requires an apex scope")
        require_candidate_knowledge_scope_id(candidate_scope_id)
    prefix_parts = _safe_knowledge_prefix(prefix)
    rows: list[dict[str, object]] = []
    if normalized_scope in {"approved", "all"}:
        snapshot = (
            capture_approved_knowledge_snapshot()
            if approved_snapshot is None
            else _require_approved_snapshot(approved_snapshot)
        )
        for item in snapshot.files:
            if prefix_parts and not _knowledge_matches_prefix(
                item.path,
                prefix_parts=prefix_parts,
                candidate=False,
            ):
                continue
            rows.append(
                {
                    "path": item.path,
                    "bytes": item.byte_count,
                    "scope": "approved",
                }
            )

    if normalized_scope in {"candidate", "all"}:
        assert candidate_apex_domain_id is not None
        candidate_root = _candidate_scope_root(
            candidate_apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        if candidate_root.is_dir() and not candidate_root.is_symlink():
            with _approved_promotion_lock(candidate_root):
                for path in sorted(candidate_root.rglob("*.md")):
                    if path.is_symlink() or not path.is_file():
                        continue
                    tail = path.relative_to(candidate_root)
                    try:
                        relative = _safe_candidate_relative(
                            Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / tail
                        ).as_posix()
                    except ValueError:
                        continue
                    if prefix_parts and not _knowledge_matches_prefix(
                        relative,
                        prefix_parts=prefix_parts,
                        candidate=True,
                    ):
                        continue
                    rows.append(
                        {
                            "path": relative,
                            "bytes": path.stat().st_size,
                            "scope": "candidate",
                        }
                    )
    return sorted(rows, key=lambda row: str(row["path"]))


def read_global_knowledge(
    relative_path: str = "index.md",
    *,
    offset: int = 0,
    max_chars: int = 12_000,
    candidate_apex_domain_id: int | None = None,
    candidate_scope_id: str | None = None,
    approved_snapshot: ApprovedKnowledgeSnapshot | None = None,
) -> dict[str, object]:
    relative = _safe_knowledge_relative(relative_path)
    virtual_relative = relative
    if _is_candidate_relative(relative):
        if candidate_apex_domain_id is None:
            raise ValueError("candidate knowledge reading requires an apex scope")
        require_candidate_knowledge_scope_id(candidate_scope_id)
        relative = _scoped_candidate_relative(
            relative,
            apex_domain_id=candidate_apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        text = _read_text(_knowledge_path(relative.as_posix()))
    else:
        snapshot = (
            capture_approved_knowledge_snapshot()
            if approved_snapshot is None
            else _require_approved_snapshot(approved_snapshot)
        )
        item = snapshot.get(relative.as_posix())
        text = "" if item is None else item.payload.decode("utf-8")
    start = max(0, int(offset))
    limit = max(1, int(max_chars))
    content = text[start : start + limit]
    return {
        "path": virtual_relative.as_posix(),
        "offset": start,
        "content": content,
        "total_chars": len(text),
        "has_more": start + len(content) < len(text),
        "next_offset": start + len(content),
    }


def write_global_knowledge(relative_path: str, content: str) -> str:
    approved = _safe_knowledge_relative(relative_path)
    if _is_candidate_relative(approved):
        raise ValueError(
            "candidate knowledge must be written through the apex-scoped candidate writer"
        )
    payload = str(content).encode("utf-8")
    root = _approved_knowledge_root()
    _ensure_plain_directory(root)
    target = _approved_knowledge_path(approved)
    _ensure_plain_directory_chain(root, target.parent)
    with _approved_promotion_lock(root):
        _enforce_approved_write_budget(
            _capture_approved_knowledge_locked(root),
            path=approved.as_posix(),
            payload=payload,
        )
        _atomic_replace_plain_file(target, payload)
    return str(target)


def write_candidate_knowledge(
    relative_path: str,
    content: str,
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
    forbidden_terms: Iterable[str] = (),
) -> str:
    """Write one apex-private candidate topic.

    The caller supplies a categorized stable virtual candidate topic path. The
    physical apex namespace is applied here and is never returned to the model;
    approved cross-site knowledge remains read-only to agents.
    """
    relative = _safe_candidate_relative(_safe_knowledge_relative(relative_path))
    scoped = _scoped_candidate_relative(
        relative,
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    issues = candidate_knowledge_noise_issues(
        f"{relative.as_posix()}\n{content}",
        forbidden_terms=forbidden_terms,
    )
    if issues:
        raise CandidateKnowledgeNoiseError(issues)
    scope_root = _candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    path = _knowledge_path(scoped.as_posix())
    _ensure_plain_directory(scope_root)
    _ensure_plain_directory_chain(scope_root, path.parent)
    with _approved_promotion_lock(scope_root):
        _enforce_candidate_knowledge_budget(
            scoped,
            content,
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        _atomic_replace_plain_file(path, str(content).encode("utf-8"))
    return str(path)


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

    candidate = _safe_candidate_relative(_safe_knowledge_relative(candidate_path))
    scoped = _scoped_candidate_relative(
        candidate,
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    source = _knowledge_path(scoped.as_posix())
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
    """Return the host-review CAS state for one approved topic.

    ``absent`` is an explicit state rather than a missing CAS precondition.
    Symlinks and non-regular files fail closed so a review command cannot be
    redirected to another knowledge asset.
    """

    approved = _safe_approved_relative(approved_path)
    root = _approved_knowledge_root()
    _ensure_plain_directory(root)
    target = _approved_knowledge_path(approved)
    with _approved_promotion_lock(root):
        return _approved_topic_state(target)


def write_reviewed_global_knowledge(
    approved_path: str,
    reviewed_content: str,
    *,
    expected_approved_sha256: str,
    forbidden_terms: Iterable[str] = (),
) -> str:
    """CAS-write host-reviewed generic guidance into approved knowledge.

    This is deliberately not exposed as an agent tool.  Callers must supply
    the exact old approved state (``absent`` or a lowercase SHA-256).  A
    process-wide file lock closes the check/replace race between concurrent
    host review commands.
    """

    approved = _safe_approved_relative(approved_path)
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

    root = _approved_knowledge_root()
    _ensure_plain_directory(root)
    target = _approved_knowledge_path(approved)
    _ensure_plain_directory_chain(root, target.parent)
    with _approved_promotion_lock(root):
        if _approved_topic_state(target) != expected:
            raise ValueError("approved knowledge topic changed during review")
        _enforce_approved_write_budget(
            _capture_approved_knowledge_locked(root),
            path=approved.as_posix(),
            payload=payload,
        )
        _atomic_replace_plain_file(target, payload)
    return str(target)


def capture_approved_knowledge_snapshot() -> ApprovedKnowledgeSnapshot:
    """Seal the approved file-set and UTF-8 bytes under the promotion lock."""

    root = _approved_knowledge_root()
    _ensure_plain_directory(root)
    with _approved_promotion_lock(root):
        return _capture_approved_knowledge_locked(root)


def candidate_knowledge_snapshot(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> dict[str, str]:
    """Return a host-only virtual-path -> SHA-256 snapshot for one apex.

    The generation supervisor captures this immediately before a run.  A
    pre-existing candidate therefore cannot be declared as a topic updated by
    the current autonomous session without actually changing its bytes through
    the scoped knowledge tool.
    """

    root = _candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    if not root.is_dir() or root.is_symlink():
        return {}
    with _approved_promotion_lock(root):
        return _capture_candidate_knowledge_locked(root)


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
    root = _candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=scope_id,
    )
    _ensure_plain_directory(root)
    with _approved_promotion_lock(root):
        baseline = _candidate_knowledge_baseline_from_snapshot(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=scope_id,
            snapshot=_capture_candidate_knowledge_locked(root),
        )
        _atomic_replace_plain_file(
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
    root = _candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=scope_id,
    )
    if not root.is_dir() or root.is_symlink():
        return None
    path = root / _CANDIDATE_BASELINE_SEAL_NAME
    with _approved_promotion_lock(root):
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
    if type(apex_domain_id) is not int or apex_domain_id <= 0:
        raise ValueError("candidate knowledge baseline requires a positive apex id")
    scope_id = require_candidate_knowledge_scope_id(candidate_scope_id)
    if (
        baseline.apex_domain_id != apex_domain_id
        or baseline.candidate_scope_id != scope_id
    ):
        raise ValueError("candidate knowledge baseline scope does not match")
    # Reconstructing the frozen value revalidates canonical paths and its
    # aggregate digest if a caller bypassed ordinary dataclass construction.
    CandidateKnowledgeBaseline(
        apex_domain_id=baseline.apex_domain_id,
        candidate_scope_id=baseline.candidate_scope_id,
        topics=baseline.topics,
        sha256=baseline.sha256,
    )
    return baseline


def _capture_candidate_knowledge_locked(root: Path) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for path in sorted(root.rglob("*.md")):
        if path.is_symlink() or not path.is_file():
            continue
        tail = path.relative_to(root)
        try:
            virtual = _safe_candidate_relative(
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
    """Return candidate topics created or changed after the session baseline.

    A missing baseline is fail-closed. Callers must capture it before exposing
    knowledge tools; otherwise prior-run candidate bytes could be mistaken for
    current-session output and enter a new model context.
    """

    if baseline is None:
        return frozenset()
    current = candidate_knowledge_snapshot(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    return frozenset(
        path
        for path, digest in current.items()
        if baseline.get(path) != digest
    )


def _enforce_candidate_knowledge_budget(
    scoped_relative: Path,
    content: str,
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> None:
    payload = str(content).encode("utf-8")
    if len(payload) > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES:
        raise CandidateKnowledgeBudgetError(
            "candidate topic exceeds the per-topic byte budget"
        )

    apex_root = _candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    target = _knowledge_path(scoped_relative.as_posix())
    files = (
        [
            path
            for path in apex_root.rglob("*.md")
            if path.is_file() and not path.is_symlink()
            and _is_valid_physical_candidate_topic(path, apex_root=apex_root)
        ]
        if apex_root.is_dir() and not apex_root.is_symlink()
        else []
    )
    existing = target if target in files else None
    resulting_count = len(files) + (0 if existing is not None else 1)
    if resulting_count > CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX:
        raise CandidateKnowledgeBudgetError(
            "candidate knowledge exceeds the per-apex topic-count budget"
        )
    current_total = sum(path.stat().st_size for path in files)
    old_size = existing.stat().st_size if existing is not None else 0
    if (
        current_total - old_size + len(payload)
        > CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX
    ):
        raise CandidateKnowledgeBudgetError(
            "candidate knowledge exceeds the per-apex total byte budget"
        )


def candidate_knowledge_noise_issues(
    content: str,
    *,
    forbidden_terms: Iterable[str] = (),
) -> list[str]:
    """Return bounded reason codes for details that should stay out of global notes.

    Deterministic checks cover literal leakage that can be recognized without
    understanding the site. The generation guide remains responsible for the
    semantic judgment: only genuinely reusable principles should be proposed.
    Reason codes intentionally omit the matched value so tool responses cannot
    echo a hostname, subject, URL, or run identifier into later prompts.
    """

    text = str(content or "")
    issues = [name for name, pattern in _CANDIDATE_NOISE_PATTERNS if pattern.search(text)]
    folded = text.casefold()
    for term in forbidden_terms:
        normalized = str(term or "").strip().casefold()
        if normalized and normalized in folded:
            issues.append("current_site_term")
            break
    return list(dict.fromkeys(issues))


def ensure_global_knowledge(files: Iterable[tuple[str, str]] | None = None) -> None:
    default_index = (
        "# Site generation knowledge\n\n"
        "Approved topics are human-reviewed cross-site or site-type deltas that are not already in the canonical "
        "prompt or generation guide. No default topic is loaded: identify a concrete reusable design gap first, "
        "then list metadata and read only a matching topic. Candidate topics are current-session review proposals; "
        "only explicit promotion by a human reviewer can make them future generation input, and prior-run candidates "
        "are never input.\n"
    )
    seeds: list[tuple[Path, bytes]] = [(Path("index.md"), default_index.encode())]
    for relative, content in files or ():
        approved = _safe_knowledge_relative(relative)
        if _is_candidate_relative(approved):
            raise ValueError("approved knowledge seed must not use the candidate/ namespace")
        seeds.append((approved, str(content).encode("utf-8")))

    root = _approved_knowledge_root()
    _ensure_plain_directory(root)
    with _approved_promotion_lock(root):
        snapshot = _capture_approved_knowledge_locked(root)
        for relative, payload in seeds:
            target = _approved_knowledge_path(relative)
            _ensure_plain_directory_chain(root, target.parent)
            if _approved_topic_state(target) != APPROVED_KNOWLEDGE_ABSENT:
                continue
            _enforce_approved_write_budget(
                snapshot,
                path=relative.as_posix(),
                payload=payload,
            )
            _atomic_replace_plain_file(target, payload)
            snapshot = _capture_approved_knowledge_locked(root)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _site_packages_root() -> Path:
    return site_packages_root_in(scripts_root())


def _knowledge_path(relative_path: str) -> Path:
    relative = _safe_knowledge_relative(relative_path)
    root = (
        _site_packages_root() / GLOBAL_KNOWLEDGE_DIR
    ).expanduser().absolute()
    _reject_symlink_ancestors(root)
    path = root.joinpath(*relative.parts)
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("knowledge path escapes the global knowledge directory") from exc
    _reject_symlink_ancestors(path)
    return path


def _safe_approved_relative(relative_path: str) -> Path:
    approved = _safe_knowledge_relative(relative_path)
    if _is_candidate_relative(approved):
        raise ValueError("approved knowledge path must not use candidate namespace")
    return approved


def _approved_knowledge_root() -> Path:
    root = (_site_packages_root() / GLOBAL_KNOWLEDGE_DIR).expanduser().absolute()
    _reject_symlink_ancestors(root)
    return root


def _approved_knowledge_path(relative: Path) -> Path:
    """Build a lexical approved path without following a leaf symlink."""

    approved = _safe_approved_relative(relative.as_posix())
    root = _approved_knowledge_root()
    return root.joinpath(*approved.parts)


def _normalize_approved_state(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized == APPROVED_KNOWLEDGE_ABSENT:
        return normalized
    if re.fullmatch(r"[0-9a-f]{64}", normalized) is None:
        raise ValueError("expected approved state must be absent or lowercase SHA-256")
    return normalized


def _approved_topic_state(path: Path) -> str:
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


def _capture_approved_knowledge_locked(root: Path) -> ApprovedKnowledgeSnapshot:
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
                # The physical candidate namespace can be independently large;
                # prune it before stat/traversal. Only a first path segment is
                # excluded, so nested directories named candidate are approved.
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
                canonical = _safe_approved_relative(relative.as_posix()).as_posix()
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
    digest.update(int(apex_domain_id).to_bytes(8, "big", signed=False))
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


def _require_approved_snapshot(
    snapshot: ApprovedKnowledgeSnapshot,
) -> ApprovedKnowledgeSnapshot:
    if not isinstance(snapshot, ApprovedKnowledgeSnapshot):
        raise ApprovedKnowledgeSnapshotError(
            "approved knowledge snapshot is unavailable"
        )
    return snapshot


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


def _ensure_plain_directory(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except FileExistsError as exc:
        raise ValueError("approved knowledge directory must be a plain directory") from exc
    if path.is_symlink() or not path.is_dir():
        raise ValueError("approved knowledge directory must be a plain directory")
    _reject_symlink_ancestors(path)


def _ensure_plain_directory_chain(root: Path, directory: Path) -> None:
    _reject_symlink_ancestors(root)
    try:
        relative = directory.relative_to(root)
    except ValueError as exc:  # pragma: no cover - safe approved paths guard this
        raise ValueError("approved knowledge path escapes the knowledge root") from exc
    current = root
    for part in relative.parts:
        current = current / part
        try:
            current.mkdir()
        except FileExistsError:
            pass
        if current.is_symlink() or not current.is_dir():
            raise ValueError("approved knowledge directory must be a plain directory")


@contextmanager
def _approved_promotion_lock(root: Path) -> Iterator[int]:
    # Lock the stable directory inode itself so read-only snapshot capture does
    # not create a repository-visible lock artifact merely by starting a round.
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(root, flags)
    except OSError as exc:
        raise ValueError("approved knowledge promotion lock is unavailable") from exc
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield descriptor
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _atomic_replace_plain_file(path: Path, payload: bytes) -> None:
    descriptor, raw = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(raw)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def _safe_knowledge_relative(relative_path: str) -> Path:
    raw = str(relative_path or "").strip()
    if "\\" in raw:
        raise ValueError("knowledge path must use forward slashes")
    relative = Path(raw)
    if (
        not relative.parts
        or relative.is_absolute()
        or relative.suffix.lower() != ".md"
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise ValueError("knowledge path must be a safe relative markdown path")
    return relative


def _reject_symlink_ancestors(path: Path) -> None:
    """Reject every existing component without resolving the lexical path."""

    absolute = Path(path).expanduser().absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ValueError(
                "approved knowledge directory chain is unavailable"
            ) from exc
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError(
                "approved knowledge directory chain must not contain symlinks"
            )


def _safe_knowledge_prefix(prefix: str | None) -> tuple[str, ...]:
    raw = str(prefix or "").strip()
    if not raw:
        return ()
    if raw.startswith("/") or "\\" in raw:
        raise ValueError("knowledge prefix must use a safe relative POSIX path")
    raw = raw.rstrip("/")
    relative = Path(raw)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("knowledge prefix must use a safe relative path")
    parts = relative.parts
    if parts and parts[0] == GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name:
        parts = parts[1:]
    if not parts:
        return ()
    return tuple(parts)


def _knowledge_matches_prefix(
    relative_path: str,
    *,
    prefix_parts: tuple[str, ...],
    candidate: bool,
) -> bool:
    parts = Path(relative_path).parts
    if candidate:
        parts = parts[1:]
    return tuple(parts[: len(prefix_parts)]) == prefix_parts


def _candidate_apex_relative(apex_domain_id: int) -> Path:
    try:
        normalized = int(apex_domain_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("candidate knowledge requires a positive apex_domain_id") from exc
    if isinstance(apex_domain_id, bool) or normalized <= 0:
        raise ValueError("candidate knowledge requires a positive apex_domain_id")
    return Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / f"{_CANDIDATE_APEX_PREFIX}{normalized}"


def require_candidate_knowledge_scope_id(value: object) -> str:
    if type(value) is not str or _CANDIDATE_SCOPE_ID_RE.fullmatch(value) is None:
        raise ValueError("candidate knowledge requires a bounded host scope")
    return value


def _candidate_scope_relative(
    apex_domain_id: int,
    *,
    candidate_scope_id: str | None,
) -> Path:
    scope_id = require_candidate_knowledge_scope_id(candidate_scope_id)
    return _candidate_apex_relative(apex_domain_id) / (
        _CANDIDATE_SCOPE_PREFIX + scope_id
    )


def _candidate_scope_root(
    apex_domain_id: int,
    *,
    candidate_scope_id: str | None,
) -> Path:
    relative = _candidate_scope_relative(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    knowledge_root = (
        _site_packages_root() / GLOBAL_KNOWLEDGE_DIR
    ).expanduser().absolute()
    _reject_symlink_ancestors(knowledge_root)
    path = knowledge_root.joinpath(*relative.parts)
    try:
        path.relative_to(knowledge_root)
    except ValueError as exc:  # pragma: no cover - guarded by strict identifiers
        raise ValueError("candidate knowledge path escapes the knowledge root") from exc
    _reject_symlink_ancestors(path)
    return path


def remove_candidate_knowledge_scope(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> bool:
    """Delete exactly one terminal host workflow's unapproved namespace."""

    root = _candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    if not root.exists():
        return False
    try:
        metadata = root.lstat()
    except OSError as exc:
        raise ValueError("candidate knowledge scope is unavailable") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("candidate knowledge scope must be a plain directory")
    with _approved_promotion_lock(root):
        shutil.rmtree(root)
    return True


def _scoped_candidate_relative(
    relative: Path,
    *,
    apex_domain_id: int,
    candidate_scope_id: str | None,
) -> Path:
    relative = _safe_candidate_relative(relative)
    tail = Path(*relative.parts[1:])
    first = tail.parts[0]
    is_storage_namespace = first.startswith(_CANDIDATE_APEX_PREFIX) and first[
        len(_CANDIDATE_APEX_PREFIX) :
    ].isdigit()
    if is_storage_namespace:
        raise ValueError("candidate knowledge paths must not include an apex namespace")
    return _candidate_scope_relative(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    ) / tail


def _safe_candidate_relative(relative: Path) -> Path:
    """Validate the only two model-writable candidate topic hierarchies."""

    if not _is_candidate_relative(relative):
        raise ValueError("model knowledge writes must use the candidate/ namespace")
    tail = relative.parts[1:]
    principles_topic = len(tail) >= 2 and tail[0] == "principles"
    site_type_topic = len(tail) >= 3 and tail[0] == "site-types"
    if not principles_topic and not site_type_topic:
        raise ValueError(
            "candidate knowledge path must be candidate/principles/<topic>.md or "
            "candidate/site-types/<type>/<topic>.md"
        )
    return relative


def _is_valid_physical_candidate_topic(path: Path, *, apex_root: Path) -> bool:
    try:
        tail = path.relative_to(apex_root)
        _safe_candidate_relative(Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / tail)
    except ValueError:
        return False
    return True


def _is_candidate_relative(relative_path: str | Path) -> bool:
    relative = Path(relative_path)
    return bool(relative.parts) and relative.parts[0] == GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(content), encoding="utf-8")
