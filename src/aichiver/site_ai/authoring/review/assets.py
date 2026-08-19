from __future__ import annotations

import shutil
import stat
from collections.abc import Iterable
from pathlib import Path

import aichiver.site_ai.authoring.review.budgets as _budgets
import aichiver.site_ai.authoring.review.paths as _paths
import aichiver.site_ai.authoring.review.promotion as _promotion
import aichiver.site_ai.authoring.review.snapshots as _snapshots


_KNOWLEDGE_SCOPES = frozenset({"approved", "candidate", "all"})


def list_global_knowledge(
    *,
    scope: str = "approved",
    candidate_apex_domain_id: int | None = None,
    candidate_scope_id: str | None = None,
    prefix: str | None = None,
    approved_snapshot: _snapshots.ApprovedKnowledgeSnapshot | None = None,
) -> list[dict[str, object]]:
    """List approved or current-scope candidate knowledge metadata."""

    normalized_scope = str(scope or "approved").strip().lower()
    if normalized_scope not in _KNOWLEDGE_SCOPES:
        raise ValueError("knowledge scope must be approved, candidate, or all")
    if normalized_scope in {"candidate", "all"}:
        if candidate_apex_domain_id is None:
            raise ValueError("candidate knowledge listing requires an apex scope")
        _paths.require_candidate_knowledge_scope_id(candidate_scope_id)
    prefix_parts = _paths.safe_knowledge_prefix(prefix)
    rows: list[dict[str, object]] = []
    if normalized_scope in {"approved", "all"}:
        snapshot = (
            _snapshots.capture_approved_knowledge_snapshot()
            if approved_snapshot is None
            else _snapshots.require_approved_snapshot(approved_snapshot)
        )
        for item in snapshot.files:
            if prefix_parts and not _paths.knowledge_matches_prefix(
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
        candidate_root = _paths.candidate_scope_root(
            candidate_apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        if candidate_root.is_dir() and not candidate_root.is_symlink():
            with _paths.knowledge_lock(candidate_root):
                for path in sorted(candidate_root.rglob("*.md")):
                    if path.is_symlink() or not path.is_file():
                        continue
                    tail = path.relative_to(candidate_root)
                    try:
                        relative = _paths.safe_candidate_relative(
                            Path(_paths.GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / tail
                        ).as_posix()
                    except ValueError:
                        continue
                    if prefix_parts and not _paths.knowledge_matches_prefix(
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
    approved_snapshot: _snapshots.ApprovedKnowledgeSnapshot | None = None,
) -> dict[str, object]:
    relative = _paths.safe_knowledge_relative(relative_path)
    virtual_relative = relative
    if _paths.is_candidate_relative(relative):
        if candidate_apex_domain_id is None:
            raise ValueError("candidate knowledge reading requires an apex scope")
        _paths.require_candidate_knowledge_scope_id(candidate_scope_id)
        relative = _paths.scoped_candidate_relative(
            relative,
            apex_domain_id=candidate_apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        text = _read_text(_paths.knowledge_path(relative.as_posix()))
    else:
        snapshot = (
            _snapshots.capture_approved_knowledge_snapshot()
            if approved_snapshot is None
            else _snapshots.require_approved_snapshot(approved_snapshot)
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


def write_candidate_knowledge(
    relative_path: str,
    content: str,
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
    forbidden_terms: Iterable[str] = (),
) -> str:
    """Write one categorized topic in an apex-private invocation scope."""

    relative = _paths.safe_candidate_relative(
        _paths.safe_knowledge_relative(relative_path)
    )
    scoped = _paths.scoped_candidate_relative(
        relative,
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    issues = _budgets.candidate_knowledge_noise_issues(
        f"{relative.as_posix()}\n{content}",
        forbidden_terms=forbidden_terms,
    )
    if issues:
        raise _budgets.CandidateKnowledgeNoiseError(issues)
    scope_root = _paths.candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    path = _paths.knowledge_path(scoped.as_posix())
    _paths.ensure_plain_directory(scope_root)
    _paths.ensure_plain_directory_chain(scope_root, path.parent)
    with _paths.knowledge_lock(scope_root):
        _budgets.enforce_candidate_knowledge_budget(
            scoped,
            content,
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        _paths.atomic_replace_plain_file(path, str(content).encode("utf-8"))
    return str(path)


def ensure_global_knowledge(files: Iterable[tuple[str, str]] | None = None) -> None:
    default_index = (
        "# Site generation knowledge\n\n"
        "Approved topics are human-reviewed cross-site or site-type knowledge that supplements the canonical prompt "
        "and generation guide. Agents may list or read these topics whenever they are useful to the current authoring "
        "task. Candidate topics are current-session review proposals; only explicit promotion by a human reviewer can "
        "make them future generation input, and prior-run candidates are never input.\n"
    )
    seeds: list[tuple[Path, bytes]] = [(Path("index.md"), default_index.encode())]
    for relative, content in files or ():
        approved = _paths.safe_knowledge_relative(relative)
        if _paths.is_candidate_relative(approved):
            raise ValueError(
                "approved knowledge seed must not use the candidate/ namespace"
            )
        seeds.append((approved, str(content).encode("utf-8")))

    root = _paths.approved_knowledge_root()
    _paths.ensure_plain_directory(root)
    with _paths.knowledge_lock(root):
        snapshot = _snapshots.capture_approved_knowledge_locked(root)
        for relative, payload in seeds:
            target = _paths.approved_knowledge_path(relative)
            _paths.ensure_plain_directory_chain(root, target.parent)
            if (
                _promotion.approved_topic_state(target)
                != _promotion.APPROVED_KNOWLEDGE_ABSENT
            ):
                continue
            _promotion.enforce_approved_write_budget(
                snapshot,
                path=relative.as_posix(),
                payload=payload,
            )
            _paths.atomic_replace_plain_file(target, payload)
            snapshot = _snapshots.capture_approved_knowledge_locked(root)


def remove_candidate_knowledge_scope(
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> bool:
    """Delete exactly one terminal host workflow's unapproved namespace."""

    root = _paths.candidate_scope_root(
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
    with _paths.knowledge_lock(root):
        shutil.rmtree(root)
    return True


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


__all__ = [
    "ensure_global_knowledge",
    "list_global_knowledge",
    "read_global_knowledge",
    "remove_candidate_knowledge_scope",
    "write_candidate_knowledge",
]
