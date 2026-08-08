from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Iterable

from webarchiver.paths import scripts_root, site_packages_root_in


GLOBAL_KNOWLEDGE_DIR = Path("knowledge")
GLOBAL_KNOWLEDGE_INDEX = GLOBAL_KNOWLEDGE_DIR / "index.md"
GLOBAL_KNOWLEDGE_CANDIDATE_DIR = GLOBAL_KNOWLEDGE_DIR / "candidate"
_KNOWLEDGE_SCOPES = frozenset({"approved", "candidate", "all"})
_CANDIDATE_APEX_PREFIX = "apex-"
CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES = 8 * 1024
CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX = 8
CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX = 32 * 1024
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


def list_global_knowledge(
    *,
    scope: str = "approved",
    candidate_apex_domain_id: int | None = None,
    prefix: str | None = None,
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
    if normalized_scope in {"candidate", "all"} and candidate_apex_domain_id is None:
        raise ValueError("candidate knowledge listing requires an apex scope")
    prefix_parts = _safe_knowledge_prefix(prefix)
    root = _site_packages_root() / GLOBAL_KNOWLEDGE_DIR
    if not root.is_dir():
        return []
    candidate_prefix = (
        _candidate_apex_relative(candidate_apex_domain_id)
        if candidate_apex_domain_id is not None
        else None
    )
    rows: list[dict[str, object]] = []
    for path in sorted(root.rglob("*.md")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        candidate = _is_candidate_relative(relative)
        if normalized_scope == "approved" and candidate:
            continue
        if normalized_scope == "candidate" and not candidate:
            continue
        if candidate and candidate_prefix is not None:
            physical_relative = Path(relative)
            try:
                candidate_tail = physical_relative.relative_to(candidate_prefix)
            except ValueError:
                continue
            virtual_candidate = Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / candidate_tail
            try:
                relative = _safe_candidate_relative(virtual_candidate).as_posix()
            except ValueError:
                # Files outside the categorized candidate namespace are not
                # generation input or current-session output.
                continue
        if prefix_parts and not _knowledge_matches_prefix(
            relative,
            prefix_parts=prefix_parts,
            candidate=candidate,
        ):
            continue
        payload = path.read_bytes()
        rows.append({"path": relative, "bytes": len(payload), "scope": "candidate" if candidate else "approved"})
    return rows


def read_global_knowledge(
    relative_path: str = "index.md",
    *,
    offset: int = 0,
    max_chars: int = 12_000,
    candidate_apex_domain_id: int | None = None,
) -> dict[str, object]:
    relative = _safe_knowledge_relative(relative_path)
    virtual_relative = relative
    if _is_candidate_relative(relative):
        if candidate_apex_domain_id is None:
            raise ValueError("candidate knowledge reading requires an apex scope")
        relative = _scoped_candidate_relative(relative, apex_domain_id=candidate_apex_domain_id)
    path = _knowledge_path(relative.as_posix())
    text = _read_text(path)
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
    relative = _safe_knowledge_relative(relative_path)
    if _is_candidate_relative(relative):
        raise ValueError(
            "candidate knowledge must be written through the apex-scoped candidate writer"
        )
    path = _knowledge_path(relative.as_posix())
    _write_text(path, content)
    return str(path)


def write_candidate_knowledge(
    relative_path: str,
    content: str,
    *,
    apex_domain_id: int,
    forbidden_terms: Iterable[str] = (),
) -> str:
    """Write one apex-private candidate topic.

    The caller supplies a categorized stable virtual candidate topic path. The
    physical apex namespace is applied here and is never returned to the model;
    approved cross-site knowledge remains read-only to agents.
    """
    relative = _safe_candidate_relative(_safe_knowledge_relative(relative_path))
    scoped = _scoped_candidate_relative(relative, apex_domain_id=apex_domain_id)
    issues = candidate_knowledge_noise_issues(
        f"{relative.as_posix()}\n{content}",
        forbidden_terms=forbidden_terms,
    )
    if issues:
        raise CandidateKnowledgeNoiseError(issues)
    _enforce_candidate_knowledge_budget(
        scoped,
        content,
        apex_domain_id=apex_domain_id,
    )
    path = _knowledge_path(scoped.as_posix())
    _write_text(path, content)
    return str(path)


def promote_candidate_knowledge(
    candidate_path: str,
    approved_path: str,
    reviewed_content: str,
    *,
    apex_domain_id: int,
    expected_candidate_sha256: str,
    forbidden_terms: Iterable[str] = (),
) -> str:
    """Promote one explicitly reviewed candidate topic into approved knowledge."""

    candidate = _safe_candidate_relative(_safe_knowledge_relative(candidate_path))
    scoped = _scoped_candidate_relative(candidate, apex_domain_id=apex_domain_id)
    source = _knowledge_path(scoped.as_posix())
    try:
        payload = source.read_bytes()
    except FileNotFoundError as exc:
        raise ValueError("candidate knowledge topic is unavailable") from exc
    observed = hashlib.sha256(payload).hexdigest()
    expected = str(expected_candidate_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or observed != expected:
        raise ValueError("candidate knowledge topic changed during review")

    approved = _safe_knowledge_relative(approved_path)
    if _is_candidate_relative(approved):
        raise ValueError("approved knowledge path must not use candidate namespace")
    content = str(reviewed_content)
    if len(content.encode("utf-8")) > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES:
        raise CandidateKnowledgeBudgetError(
            "approved topic exceeds the reviewed per-topic byte budget"
        )
    issues = candidate_knowledge_noise_issues(
        f"{approved.as_posix()}\n{content}",
        forbidden_terms=forbidden_terms,
    )
    if issues:
        raise CandidateKnowledgeNoiseError(issues)
    target = _knowledge_path(approved.as_posix())
    _write_text(target, content)
    return str(target)


def candidate_knowledge_snapshot(*, apex_domain_id: int) -> dict[str, str]:
    """Return a host-only virtual-path -> SHA-256 snapshot for one apex.

    The generation supervisor captures this immediately before a run.  A
    pre-existing candidate therefore cannot be declared as a topic updated by
    the current autonomous session without actually changing its bytes through
    the scoped knowledge tool.
    """

    root = _candidate_apex_root(apex_domain_id)
    if not root.is_dir() or root.is_symlink():
        return {}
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
    baseline: dict[str, str] | None,
) -> frozenset[str]:
    """Return candidate topics created or changed after the session baseline.

    A missing baseline is fail-closed. Callers must capture it before exposing
    knowledge tools; otherwise prior-run candidate bytes could be mistaken for
    current-session output and enter a new model context.
    """

    if baseline is None:
        return frozenset()
    current = candidate_knowledge_snapshot(apex_domain_id=apex_domain_id)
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
) -> None:
    payload = str(content).encode("utf-8")
    if len(payload) > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES:
        raise CandidateKnowledgeBudgetError(
            "candidate topic exceeds the per-topic byte budget"
        )

    apex_root = _candidate_apex_root(apex_domain_id)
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
    root = _site_packages_root() / GLOBAL_KNOWLEDGE_DIR
    root.mkdir(parents=True, exist_ok=True)
    index = root / "index.md"
    if not index.exists():
        _write_text(
            index,
            "# Site generation knowledge\n\n"
            "Approved topics are a frozen cross-site prompt library. Use list_knowledge with a topic-directory "
            "prefix, then read only files that resolve a current uncertainty. Candidate topics are current-session "
            "outputs pending review, never prior-run generation input; only explicitly promoted approved guidance "
            "may enter a later session.\n",
        )
    for relative, content in files or ():
        approved_relative = _safe_knowledge_relative(relative)
        if _is_candidate_relative(approved_relative):
            raise ValueError("approved knowledge seed must not use the candidate/ namespace")
        path = _knowledge_path(approved_relative.as_posix())
        if not path.exists():
            _write_text(path, content)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _site_packages_root() -> Path:
    return site_packages_root_in(scripts_root())


def _knowledge_path(relative_path: str) -> Path:
    relative = _safe_knowledge_relative(relative_path)
    root = (_site_packages_root() / GLOBAL_KNOWLEDGE_DIR).resolve(strict=False)
    path = (root / relative).resolve(strict=False)
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("knowledge path escapes the global knowledge directory") from exc
    return path


def _safe_knowledge_relative(relative_path: str) -> Path:
    relative = Path(str(relative_path or "").strip())
    if (
        not relative.parts
        or relative.is_absolute()
        or relative.suffix.lower() != ".md"
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise ValueError("knowledge path must be a safe relative markdown path")
    return relative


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


def _candidate_apex_root(apex_domain_id: int) -> Path:
    root = (_site_packages_root() / GLOBAL_KNOWLEDGE_DIR).resolve(strict=False)
    path = (root / _candidate_apex_relative(apex_domain_id)).resolve(strict=False)
    try:
        path.relative_to(root)
    except ValueError as exc:  # pragma: no cover - guarded by integer namespace
        raise ValueError("candidate knowledge path escapes the knowledge root") from exc
    return path


def _scoped_candidate_relative(relative: Path, *, apex_domain_id: int) -> Path:
    relative = _safe_candidate_relative(relative)
    tail = Path(*relative.parts[1:])
    first = tail.parts[0]
    is_storage_namespace = first.startswith(_CANDIDATE_APEX_PREFIX) and first[
        len(_CANDIDATE_APEX_PREFIX) :
    ].isdigit()
    if is_storage_namespace:
        raise ValueError("candidate knowledge paths must not include an apex namespace")
    return _candidate_apex_relative(apex_domain_id) / tail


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
