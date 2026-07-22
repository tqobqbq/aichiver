from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable

from webarchiver.paths import site_packages_root_in
from webarchiver.script_runtime.loader import get_script_root


GLOBAL_ASSETS = {
    "global_prompt": Path("global_prompt.md"),
    "global_notes": Path("global_notes.md"),
}

GLOBAL_KNOWLEDGE_DIR = Path("knowledge")
GLOBAL_KNOWLEDGE_INDEX = GLOBAL_KNOWLEDGE_DIR / "index.md"
GLOBAL_KNOWLEDGE_CANDIDATE_DIR = GLOBAL_KNOWLEDGE_DIR / "candidate"
_KNOWLEDGE_SCOPES = frozenset({"approved", "candidate", "all"})
_CANDIDATE_APEX_PREFIX = "apex-"

PACKAGE_ASSETS = {
    "local_prompt": Path("prompts") / "local_prompt.md",
    "local_notes": Path("notes") / "local_notes.md",
    "route_notes": Path("notes") / "route_notes.md",
    "known_failures": Path("notes") / "known_failures.md",
}


def read_global_assets() -> dict[str, str]:
    root = _site_packages_root()
    return {key: _read_text(root / relative) for key, relative in GLOBAL_ASSETS.items()}


def write_global_asset(key: str, content: str) -> str:
    if key not in GLOBAL_ASSETS:
        raise ValueError(f"unsupported global asset: {key}")
    path = _site_packages_root() / GLOBAL_ASSETS[key]
    _write_text(path, content)
    return str(path)


def list_global_knowledge(
    *,
    scope: str = "approved",
    candidate_apex_domain_id: int | None = None,
) -> list[dict[str, object]]:
    """List markdown knowledge metadata without loading file contents.

    Approved files live at the knowledge root (including ``index.md``). Model
    writes are confined to an apex-private physical directory under
    ``candidate/``. Scoped callers see only the stable virtual
    ``candidate/<topic>.md`` paths, so neither another apex's notes nor the
    storage namespace leak into a model prompt.
    """
    normalized_scope = str(scope or "approved").strip().lower()
    if normalized_scope not in _KNOWLEDGE_SCOPES:
        raise ValueError("knowledge scope must be approved, candidate, or all")
    if normalized_scope in {"candidate", "all"} and candidate_apex_domain_id is None:
        raise ValueError("candidate knowledge listing requires an apex scope")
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
            relative = (Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / candidate_tail).as_posix()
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
    path = _knowledge_path(relative_path)
    _write_text(path, content)
    return str(path)


def write_candidate_knowledge(
    relative_path: str,
    content: str,
    *,
    apex_domain_id: int,
) -> str:
    """Write one apex-private candidate topic.

    The caller supplies a stable virtual ``candidate/<topic>.md`` path. The
    physical apex namespace is applied here and is never returned to the model.
    Approved cross-site knowledge remains read-only to agents.
    """
    relative = _safe_knowledge_relative(relative_path)
    if not _is_candidate_relative(relative):
        raise ValueError("model knowledge writes must use the candidate/ namespace")
    scoped = _scoped_candidate_relative(relative, apex_domain_id=apex_domain_id)
    return write_global_knowledge(scoped.as_posix(), content)


def ensure_global_knowledge(files: Iterable[tuple[str, str]] | None = None) -> None:
    root = _site_packages_root() / GLOBAL_KNOWLEDGE_DIR
    root.mkdir(parents=True, exist_ok=True)
    index = root / "index.md"
    if not index.exists():
        _write_text(
            index,
            "# Site generation knowledge\n\n"
            "Read only topic files relevant to the current evidence; use list_knowledge first. "
            "Files under candidate/ are private to the current apex and are not approved cross-site guidance.\n",
        )
    for relative, content in files or ():
        path = _knowledge_path(relative)
        if not path.exists():
            _write_text(path, content)


def read_package_assets(package_path: str) -> dict[str, str]:
    root = Path(package_path)
    return {key: _read_text(root / relative) for key, relative in PACKAGE_ASSETS.items()}


def write_package_asset(package_path: str, key: str, content: str) -> str:
    if key not in PACKAGE_ASSETS:
        raise ValueError(f"unsupported package asset: {key}")
    path = Path(package_path) / PACKAGE_ASSETS[key]
    _write_text(path, content)
    return str(path)


def append_review_event(package_path: str, *, event: str, payload: dict[str, object]) -> None:
    path = Path(package_path) / "reviews" / "review_history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"event": event, "recorded_at": datetime.now(UTC).isoformat(), **payload}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _site_packages_root() -> Path:
    return site_packages_root_in(get_script_root())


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


def _candidate_apex_relative(apex_domain_id: int) -> Path:
    try:
        normalized = int(apex_domain_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("candidate knowledge requires a positive apex_domain_id") from exc
    if isinstance(apex_domain_id, bool) or normalized <= 0:
        raise ValueError("candidate knowledge requires a positive apex_domain_id")
    return Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / f"{_CANDIDATE_APEX_PREFIX}{normalized}"


def _scoped_candidate_relative(relative: Path, *, apex_domain_id: int) -> Path:
    if not _is_candidate_relative(relative):
        raise ValueError("candidate knowledge path must use the candidate/ namespace")
    tail = Path(*relative.parts[1:])
    if not tail.parts:
        raise ValueError("candidate knowledge path must name a markdown topic")
    first = tail.parts[0]
    is_storage_namespace = first.startswith(_CANDIDATE_APEX_PREFIX) and first[
        len(_CANDIDATE_APEX_PREFIX) :
    ].isdigit()
    if is_storage_namespace:
        raise ValueError("candidate knowledge paths must not include an apex namespace")
    return _candidate_apex_relative(apex_domain_id) / tail


def _is_candidate_relative(relative_path: str | Path) -> bool:
    relative = Path(relative_path)
    return bool(relative.parts) and relative.parts[0] == GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(content), encoding="utf-8")
