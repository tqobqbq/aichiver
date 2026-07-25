from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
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
CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES = 8 * 1024
CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX = 8
CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX = 32 * 1024
CANDIDATE_KNOWLEDGE_BASELINE_ENV = (
    "WEBARCHIVER_SITE_AI_MCP_CANDIDATE_KNOWLEDGE_BASELINE"
)
REVIEW_HISTORY_MAX_BYTES = 16 * 1024 * 1024

_REVIEW_DIRNAME = "reviews"
_REVIEW_HISTORY_NAME = "review_history.jsonl"
_REVIEW_TEMP_PREFIX = ".review_history."
_REVIEW_TEMP_ATTEMPTS = 32
_REVIEW_IO_CHUNK_BYTES = 1024 * 1024
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_DIRECTORY_OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC
_REGULAR_OPEN_FLAGS = os.O_NOFOLLOW | _CLOEXEC | _NONBLOCK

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


class ReviewHistoryError(ValueError):
    """A review history cannot be updated without preserving a valid JSONL file."""


class ReviewHistoryBudgetExceeded(ReviewHistoryError):
    """A review history update exceeded its bounded copy-on-write budget."""


PACKAGE_ASSETS = {
    "local_prompt": Path("prompts") / "local_prompt.md",
    "local_notes": Path("notes") / "local_notes.md",
    "route_notes": Path("notes") / "route_notes.md",
    "known_failures": Path("notes") / "known_failures.md",
}


def read_global_assets() -> dict[str, str]:
    """Read legacy admin/review assets, never generation-agent knowledge."""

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
                # Legacy uncategorized candidates remain host data, but are no
                # longer valid generation input or current-session output.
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


def read_package_assets(package_path: str) -> dict[str, str]:
    root = Path(package_path)
    return {key: _read_text(root / relative) for key, relative in PACKAGE_ASSETS.items()}


def write_package_asset(package_path: str, key: str, content: str) -> str:
    if key not in PACKAGE_ASSETS:
        raise ValueError(f"unsupported package asset: {key}")
    path = Path(package_path) / PACKAGE_ASSETS[key]
    _write_text(path, content)
    return str(path)


def append_review_event_rows(package_path: str, rows: Iterable[str]) -> None:
    """Atomically append a bounded, valid JSONL batch across processes."""

    batch = _review_event_batch(rows)
    if not batch:
        return
    package_fd = _open_review_directory(Path(package_path), label="site package")
    try:
        reviews_fd = _open_reviews_directory(package_fd)
        try:
            _append_review_batch(reviews_fd, batch)
        finally:
            os.close(reviews_fd)
    finally:
        os.close(package_fd)


def _review_event_batch(rows: Iterable[str]) -> bytes:
    payload = bytearray()
    for row in rows:
        if not isinstance(row, str) or not row:
            raise ReviewHistoryError("review audit rows must be non-empty strings")
        encoded = row.encode("utf-8")
        if len(payload) + len(encoded) > REVIEW_HISTORY_MAX_BYTES:
            raise ReviewHistoryBudgetExceeded(
                f"review audit batch exceeds {REVIEW_HISTORY_MAX_BYTES} bytes"
            )
        _validate_review_jsonl(encoded, label="review audit batch")
        payload.extend(encoded)
    return bytes(payload)


def _open_review_directory(path: Path, *, label: str, dir_fd: int | None = None) -> int:
    if dir_fd is None and (not str(path).strip() or not path.name or ".." in path.parts):
        raise ReviewHistoryError("review audit package path must name a safe directory")
    try:
        descriptor = os.open(path, _DIRECTORY_OPEN_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise ReviewHistoryError(f"review audit {label} must be a plain directory") from exc
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise ReviewHistoryError(f"review audit {label} must be a plain directory")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _open_reviews_directory(package_fd: int) -> int:
    created = False
    try:
        os.mkdir(_REVIEW_DIRNAME, mode=0o755, dir_fd=package_fd)
        created = True
    except FileExistsError:
        pass
    except OSError as exc:
        raise ReviewHistoryError("review audit directory cannot be created safely") from exc
    reviews_fd = _open_review_directory(
        Path(_REVIEW_DIRNAME),
        label="reviews directory",
        dir_fd=package_fd,
    )
    if created:
        try:
            os.fsync(package_fd)
        except BaseException:
            os.close(reviews_fd)
            raise
    return reviews_fd


def _append_review_batch(reviews_fd: int, batch: bytes) -> None:
    fcntl.flock(reviews_fd, fcntl.LOCK_EX)
    history_fd: int | None = None
    temporary_fd: int | None = None
    temporary_name: str | None = None
    temporary_state: os.stat_result | None = None
    replaced = False
    try:
        history_fd, history_state = _open_existing_history(reviews_fd)
        existing = (
            _read_bounded_history(history_fd, history_state)
            if history_fd is not None and history_state is not None
            else b""
        )
        _validate_review_jsonl(existing, label="existing review history")
        if len(existing) + len(batch) > REVIEW_HISTORY_MAX_BYTES:
            raise ReviewHistoryBudgetExceeded(
                f"review history exceeds {REVIEW_HISTORY_MAX_BYTES} bytes"
            )
        temporary_fd, temporary_name, temporary_state = _create_review_temp(
            reviews_fd,
            mode=(stat.S_IMODE(history_state.st_mode) if history_state else 0o644),
        )
        _write_all(temporary_fd, existing)
        _write_all(temporary_fd, batch)
        os.fsync(temporary_fd)
        _require_temp_complete(
            temporary_fd,
            temporary_state,
            size=len(existing) + len(batch),
        )
        _require_history_unchanged(
            reviews_fd,
            history_fd=history_fd,
            expected=history_state,
        )
        _require_entry_identity(
            reviews_fd,
            temporary_name,
            temporary_state,
            label="temporary file",
        )
        os.replace(
            temporary_name,
            _REVIEW_HISTORY_NAME,
            src_dir_fd=reviews_fd,
            dst_dir_fd=reviews_fd,
        )
        replaced = True
        os.fsync(reviews_fd)
    finally:
        if history_fd is not None:
            os.close(history_fd)
        if temporary_fd is not None:
            os.close(temporary_fd)
        if temporary_name is not None and temporary_state is not None and not replaced:
            _unlink_owned_temp(reviews_fd, temporary_name, temporary_state)


def _open_regular_at(
    directory_fd: int,
    name: str,
    flags: int,
    *,
    mode: int = 0o600,
    label: str,
) -> tuple[int, os.stat_result]:
    try:
        descriptor = os.open(
            name,
            flags | _REGULAR_OPEN_FLAGS,
            mode,
            dir_fd=directory_fd,
        )
    except OSError as exc:
        raise ReviewHistoryError(f"review audit {label} must be a plain regular file") from exc
    try:
        state = os.fstat(descriptor)
        if not stat.S_ISREG(state.st_mode):
            raise ReviewHistoryError(
                f"review audit {label} must be a plain regular file"
            )
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor, state


def _open_existing_history(
    reviews_fd: int,
) -> tuple[int | None, os.stat_result | None]:
    try:
        return _open_regular_at(
            reviews_fd,
            _REVIEW_HISTORY_NAME,
            os.O_RDONLY,
            label="history file",
        )
    except ReviewHistoryError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            return None, None
        raise


def _read_bounded_history(descriptor: int, initial: os.stat_result) -> bytes:
    if initial.st_size > REVIEW_HISTORY_MAX_BYTES:
        raise ReviewHistoryBudgetExceeded(
            f"existing review history exceeds {REVIEW_HISTORY_MAX_BYTES} bytes"
        )
    payload = bytearray()
    while True:
        chunk = os.read(
            descriptor,
            min(
                _REVIEW_IO_CHUNK_BYTES,
                REVIEW_HISTORY_MAX_BYTES + 1 - len(payload),
            ),
        )
        if not chunk:
            break
        payload.extend(chunk)
        if len(payload) > REVIEW_HISTORY_MAX_BYTES:
            raise ReviewHistoryBudgetExceeded(
                f"existing review history exceeds {REVIEW_HISTORY_MAX_BYTES} bytes"
            )
    final = os.fstat(descriptor)
    if (
        final.st_size != len(payload)
        or final.st_size != initial.st_size
        or final.st_mtime_ns != initial.st_mtime_ns
        or final.st_ctime_ns != initial.st_ctime_ns
    ):
        raise ReviewHistoryError("existing review history changed while it was read")
    return bytes(payload)


def _create_review_temp(
    reviews_fd: int,
    *,
    mode: int,
) -> tuple[int, str, os.stat_result]:
    for _ in range(_REVIEW_TEMP_ATTEMPTS):
        name = f"{_REVIEW_TEMP_PREFIX}{secrets.token_hex(12)}.tmp"
        try:
            descriptor, state = _open_regular_at(
                reviews_fd,
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                mode=mode,
                label="temporary file",
            )
            return descriptor, name, state
        except ReviewHistoryError as exc:
            if isinstance(exc.__cause__, FileExistsError):
                continue
            raise
    raise ReviewHistoryError("cannot allocate a unique review history temporary file")


def _write_all(descriptor: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("review history write made no progress")
        view = view[written:]


def _require_temp_complete(
    descriptor: int,
    expected: os.stat_result,
    *,
    size: int,
) -> None:
    current = os.fstat(descriptor)
    if (
        not stat.S_ISREG(current.st_mode)
        or current.st_dev != expected.st_dev
        or current.st_ino != expected.st_ino
        or current.st_size != size
    ):
        raise ReviewHistoryError("review history temporary file is incomplete")


def _unlink_owned_temp(
    reviews_fd: int,
    name: str,
    expected: os.stat_result,
) -> None:
    try:
        current = os.stat(name, dir_fd=reviews_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if (
        stat.S_ISREG(current.st_mode)
        and current.st_dev == expected.st_dev
        and current.st_ino == expected.st_ino
    ):
        os.unlink(name, dir_fd=reviews_fd)


def _require_history_unchanged(
    reviews_fd: int,
    *,
    history_fd: int | None,
    expected: os.stat_result | None,
) -> None:
    if history_fd is None or expected is None:
        try:
            os.stat(
                _REVIEW_HISTORY_NAME,
                dir_fd=reviews_fd,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            return
        raise ReviewHistoryError("review history appeared during atomic update")
    current = os.fstat(history_fd)
    if (
        current.st_dev != expected.st_dev
        or current.st_ino != expected.st_ino
        or current.st_size != expected.st_size
        or current.st_mtime_ns != expected.st_mtime_ns
        or current.st_ctime_ns != expected.st_ctime_ns
    ):
        raise ReviewHistoryError("existing review history changed during atomic update")
    _require_entry_identity(
        reviews_fd,
        _REVIEW_HISTORY_NAME,
        expected,
        label="history file",
    )


def _require_entry_identity(
    directory_fd: int,
    name: str,
    expected: os.stat_result,
    *,
    label: str,
) -> None:
    try:
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except OSError as exc:
        raise ReviewHistoryError(f"review audit {label} changed during update") from exc
    if (
        not stat.S_ISREG(current.st_mode)
        or current.st_dev != expected.st_dev
        or current.st_ino != expected.st_ino
    ):
        raise ReviewHistoryError(f"review audit {label} changed during update")


def _validate_review_jsonl(payload: bytes, *, label: str) -> None:
    if not payload:
        return
    if not payload.endswith(b"\n"):
        raise ReviewHistoryError(f"{label} must end with a newline")
    start = 0
    while start < len(payload):
        end = payload.find(b"\n", start)
        raw_line = payload[start:end]
        if not raw_line:
            raise ReviewHistoryError(f"{label} contains an empty row")
        try:
            row = json.loads(
                raw_line.decode("utf-8"),
                parse_constant=_reject_review_json_constant,
            )
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise ReviewHistoryError(f"{label} contains invalid JSON") from exc
        if not isinstance(row, dict):
            raise ReviewHistoryError(f"{label} rows must be JSON objects")
        start = end + 1


def _reject_review_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant is not allowed: {value}")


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
