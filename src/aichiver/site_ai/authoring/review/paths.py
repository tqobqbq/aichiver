from __future__ import annotations

import os
import re
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import fcntl

from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.paths import scripts_root, site_packages_root_in


GLOBAL_KNOWLEDGE_DIR = Path("knowledge")
GLOBAL_KNOWLEDGE_INDEX = GLOBAL_KNOWLEDGE_DIR / "index.md"
GLOBAL_KNOWLEDGE_CANDIDATE_DIR = GLOBAL_KNOWLEDGE_DIR / "candidate"
_CANDIDATE_APEX_PREFIX = "apex-"
_CANDIDATE_SCOPE_PREFIX = "scope-"
_SIGNED_INT32_MIN = -SIGNED_INT32_MAX - 1
_CANDIDATE_SCOPE_ID_RE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,94}[a-z0-9])?\Z"
)


def site_packages_root() -> Path:
    from aichiver.settings import authoring_settings

    return site_packages_root_in(scripts_root(authoring_settings().scripts_root))


def knowledge_path(relative_path: str) -> Path:
    relative = safe_knowledge_relative(relative_path)
    root = (site_packages_root() / GLOBAL_KNOWLEDGE_DIR).expanduser().absolute()
    reject_symlink_ancestors(root)
    path = root.joinpath(*relative.parts)
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("knowledge path escapes the global knowledge directory") from exc
    reject_symlink_ancestors(path)
    return path


def safe_approved_relative(relative_path: str) -> Path:
    approved = safe_knowledge_relative(relative_path)
    if is_candidate_relative(approved):
        raise ValueError("approved knowledge path must not use candidate namespace")
    return approved


def approved_knowledge_root() -> Path:
    root = (site_packages_root() / GLOBAL_KNOWLEDGE_DIR).expanduser().absolute()
    reject_symlink_ancestors(root)
    return root


def approved_knowledge_path(relative: Path) -> Path:
    """Build a lexical approved path without following a leaf symlink."""

    approved = safe_approved_relative(relative.as_posix())
    return approved_knowledge_root().joinpath(*approved.parts)


def ensure_plain_directory(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except FileExistsError as exc:
        raise ValueError("approved knowledge directory must be a plain directory") from exc
    if path.is_symlink() or not path.is_dir():
        raise ValueError("approved knowledge directory must be a plain directory")
    reject_symlink_ancestors(path)


def ensure_plain_directory_chain(root: Path, directory: Path) -> None:
    reject_symlink_ancestors(root)
    try:
        relative = directory.relative_to(root)
    except ValueError as exc:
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
def knowledge_lock(root: Path) -> Iterator[int]:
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


def atomic_replace_plain_file(path: Path, payload: bytes) -> None:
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


def safe_knowledge_relative(relative_path: str) -> Path:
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


def reject_symlink_ancestors(path: Path) -> None:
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


def safe_knowledge_prefix(prefix: str | None) -> tuple[str, ...]:
    raw = str(prefix or "").strip()
    if not raw:
        return ()
    if raw.startswith("/") or "\\" in raw:
        raise ValueError("knowledge prefix must use a safe relative POSIX path")
    raw = raw.rstrip("/")
    relative = Path(raw)
    if relative.is_absolute() or any(
        part in {"", ".", ".."} for part in relative.parts
    ):
        raise ValueError("knowledge prefix must use a safe relative path")
    parts = relative.parts
    if parts and parts[0] == GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name:
        parts = parts[1:]
    return tuple(parts)


def knowledge_matches_prefix(
    relative_path: str,
    *,
    prefix_parts: tuple[str, ...],
    candidate: bool,
) -> bool:
    parts = Path(relative_path).parts
    if candidate:
        parts = parts[1:]
    return tuple(parts[: len(prefix_parts)]) == prefix_parts


def require_candidate_knowledge_apex_domain_id(value: object) -> int:
    """Return an exact PostgreSQL ``INTEGER`` identity, including zero."""

    if type(value) is not int or not _SIGNED_INT32_MIN <= value <= SIGNED_INT32_MAX:
        raise ValueError(
            "candidate knowledge apex_domain_id must be an integer in "
            f"{_SIGNED_INT32_MIN}..{SIGNED_INT32_MAX}"
        )
    return value


def candidate_apex_relative(apex_domain_id: int) -> Path:
    normalized = require_candidate_knowledge_apex_domain_id(apex_domain_id)
    return Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / (
        f"{_CANDIDATE_APEX_PREFIX}{normalized}"
    )


def require_candidate_knowledge_scope_id(value: object) -> str:
    if type(value) is not str or _CANDIDATE_SCOPE_ID_RE.fullmatch(value) is None:
        raise ValueError("candidate knowledge requires a bounded host scope")
    return value


def candidate_scope_relative(
    apex_domain_id: int,
    *,
    candidate_scope_id: str | None,
) -> Path:
    scope_id = require_candidate_knowledge_scope_id(candidate_scope_id)
    return candidate_apex_relative(apex_domain_id) / (
        _CANDIDATE_SCOPE_PREFIX + scope_id
    )


def candidate_scope_root(
    apex_domain_id: int,
    *,
    candidate_scope_id: str | None,
) -> Path:
    relative = candidate_scope_relative(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    knowledge_root = (
        site_packages_root() / GLOBAL_KNOWLEDGE_DIR
    ).expanduser().absolute()
    reject_symlink_ancestors(knowledge_root)
    path = knowledge_root.joinpath(*relative.parts)
    try:
        path.relative_to(knowledge_root)
    except ValueError as exc:
        raise ValueError("candidate knowledge path escapes the knowledge root") from exc
    reject_symlink_ancestors(path)
    return path


def scoped_candidate_relative(
    relative: Path,
    *,
    apex_domain_id: int,
    candidate_scope_id: str | None,
) -> Path:
    relative = safe_candidate_relative(relative)
    tail = Path(*relative.parts[1:])
    first = tail.parts[0]
    is_storage_namespace = first.startswith(_CANDIDATE_APEX_PREFIX) and first[
        len(_CANDIDATE_APEX_PREFIX) :
    ].isdigit()
    if is_storage_namespace:
        raise ValueError("candidate knowledge paths must not include an apex namespace")
    return candidate_scope_relative(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    ) / tail


def safe_candidate_relative(relative: Path) -> Path:
    """Validate the only two model-writable candidate topic hierarchies."""

    if not is_candidate_relative(relative):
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


def is_valid_physical_candidate_topic(path: Path, *, scope_root: Path) -> bool:
    try:
        tail = path.relative_to(scope_root)
        safe_candidate_relative(Path(GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name) / tail)
    except ValueError:
        return False
    return True


def is_candidate_relative(relative_path: str | Path) -> bool:
    relative = Path(relative_path)
    return bool(relative.parts) and (
        relative.parts[0] == GLOBAL_KNOWLEDGE_CANDIDATE_DIR.name
    )


__all__ = [
    "GLOBAL_KNOWLEDGE_CANDIDATE_DIR",
    "GLOBAL_KNOWLEDGE_DIR",
    "GLOBAL_KNOWLEDGE_INDEX",
    "require_candidate_knowledge_apex_domain_id",
    "require_candidate_knowledge_scope_id",
]
